"""E16c: historia Garmina w Profilach (wykresy, tabela 14 dni) i „mięśnie” z Zepp w kg."""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from dieta.settings import Settings
from dieta.store import ActivityDay, BodyRow, Store
from dieta.web.app import build_card, create_app
from dieta.web.chart import activity_chart, body_chart

DAY = date(2026, 11, 20)


def _day(
    day: date,
    total: int | None = 2400,
    steps: int | None = 9000,
    *,
    wellness: bool = True,
    complete: bool = True,
    active: int | None = 600,
) -> ActivityDay:
    return ActivityDay(day, total, active, 1800, steps, 45, wellness, "23:59", complete, 0)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, log_level="info", dev=True, person_1_name="Ala", person_2_name="Ola")


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(_settings(tmp_path)), follow_redirects=False)


def _store(tmp_path: Path) -> Store:
    return Store(_settings(tmp_path).db_path)


def _bars(svg: str) -> list[str]:
    return re.findall(r'<rect [^>]*class="(wc-bar[^"]*)"', svg)


def _svgs(html: str) -> list[str]:
    return re.findall(r"<svg viewBox.*?</svg>", html, re.S)


def test_activity_chart_empty_without_data() -> None:
    assert activity_chart([]) == ""
    assert activity_chart([_day(DAY, wellness=False)]) == ""
    assert activity_chart([_day(DAY, None, None)]) == ""


def test_activity_chart_has_two_separate_charts_with_labels() -> None:
    html = activity_chart([_day(DAY - timedelta(days=2), 2000, 4000), _day(DAY, 2500, 12000)])
    kcal, steps = _svgs(html)
    assert 'role="img"' in kcal and "aria-label=" in kcal and "kcal" in kcal
    assert 'role="img"' in steps and "aria-label=" in steps and "krok" in steps.lower()
    assert ">2500<" in kcal and ">0<" in kcal and ">18.11<" in kcal and ">20.11<" in kcal
    assert ">12000<" in steps and ">0<" in steps
    assert html.count('class="dz-sub"') == 2 and html.count("dzień niepełny") == 2


def test_activity_chart_marks_incomplete_day() -> None:
    html = activity_chart([_day(DAY - timedelta(days=1)), _day(DAY, complete=False)])
    for svg in _svgs(html):
        assert _bars(svg) == ["wc-bar", "wc-bar wc-bar-partial"]


def test_activity_chart_skips_day_without_watch_and_keeps_gap() -> None:
    rows = [_day(DAY - timedelta(days=2)), _day(DAY - timedelta(days=1), wellness=False), _day(DAY)]
    kcal, steps = _svgs(activity_chart(rows))
    for svg in (kcal, steps):
        xs = [float(x) for x in re.findall(r'<rect x="([\d.]+)"', svg)]
        assert len(xs) == 2
        # trzy dni na osi: odstęp między słupkami to dwa miejsca z trzech, luka zostaje
        assert 2 * 548 / 3 - 1 < xs[1] - xs[0] < 2 * 548 / 3 + 1


def test_activity_chart_single_series_gives_single_chart() -> None:
    only_steps = activity_chart([_day(DAY, None, 5000)])
    (svg,) = _svgs(only_steps)
    assert "krok" in svg.lower()
    only_kcal = activity_chart([_day(DAY, 2100, None)])
    (svg,) = _svgs(only_kcal)
    assert "kcal" in svg


def test_activity_chart_zero_steps_does_not_divide_by_zero() -> None:
    assert len(_svgs(activity_chart([_day(DAY, None, 0)]))) == 1


def test_activity_bars_show_value_on_hover_and_tap() -> None:
    html = activity_chart([_day(DAY - timedelta(days=1), 2526, 9850), _day(DAY, 743, 133, complete=False)])
    kcal, steps = _svgs(html)
    assert re.findall(r'<text [^>]*class="wc-tip"[^>]*>(.*?)</text>', kcal) == [
        "19.11 · 2526 kcal",
        "20.11 · 743 kcal (niepełny)",
    ]
    assert re.findall(r'<text [^>]*class="wc-tip"[^>]*>(.*?)</text>', steps) == [
        "19.11 · kroki 9850",
        "20.11 · kroki 133 (niepełny)",
    ]
    # stuknięcie daje fokus, ale 90 słupków nie wchodzi do kolejki Tab; pole trafienia na całą wysokość
    assert kcal.count('<g class="wc-b" tabindex="-1">') == 2
    heights = re.findall(r'<rect class="wc-hit" [^>]*height="([\d.]+)"', kcal)
    assert len(heights) == 2 and heights[0] == heights[1]


def test_card_uses_90_day_window_and_14_newest_rows(tmp_path: Path) -> None:
    store = _store(tmp_path)
    today = date.today()
    inside = [_day(today - timedelta(days=i), 2000 + i) for i in range(20)]
    edge = _day(today - timedelta(days=89), 2222)
    outside = _day(today - timedelta(days=90), 9999)
    store.upsert_activity_days(1, [*inside, edge, outside])
    card = build_card(store, _settings(tmp_path), 1)
    assert [r.day for r in card.activity_rows] == [today - timedelta(days=i) for i in range(14)]
    kcal = _svgs(card.activity_chart)[0]
    assert len(_bars(kcal)) == 21
    assert "9999" not in kcal and ">2222<" in kcal
    assert (today - timedelta(days=89)).strftime("%d.%m") in kcal


def test_card_without_activity_is_empty(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.upsert_activity_days(1, [_day(date.today(), wellness=False)])
    card = build_card(store, _settings(tmp_path), 1)
    assert card.activity_chart == "" and card.activity_rows == []


def test_profile_page_without_activity_has_no_history(tmp_path: Path) -> None:
    html = _client(tmp_path).get("/profile").text
    assert "Ostatnie 14 dni" not in html and "wc-bar" not in html


def test_profile_page_shows_charts_and_table_without_linked_account(tmp_path: Path) -> None:
    c = _client(tmp_path)
    today = date.today()
    days = [_day(today - timedelta(days=i), 2500, 7000) for i in range(1, 20)]
    days.append(_day(today, 1100, None, complete=False, active=None))
    days.append(_day(today - timedelta(days=25), 100, 1, wellness=False))
    _store(tmp_path).upsert_activity_days(1, days)
    html = c.get("/profile").text
    assert html.count("Ostatnie 14 dni") == 1  # druga osoba bez danych
    assert "wc-bar wc-bar-partial" in html
    assert html.index("wc-bar") < html.index("<summary>Konto Garmin</summary>")
    # aktywność razem z tabelą stoi nad ręcznym wpisem wagi
    assert html.index("<summary>Ostatnie 14 dni</summary>") < html.index(
        "<summary>Wpisz wagę ręcznie</summary>"
    )
    assert html.index("<summary>Ostatnie 14 dni</summary>") < html.index("<summary>Konto Garmin</summary>")
    assert '<details class="dz-details">\n    <summary>Ostatnie 14 dni</summary>' in html
    table = html.split("<summary>Ostatnie 14 dni</summary>")[1].split("</table>")[0]
    assert 'class="dz-table"' in table
    assert re.findall(r"<th>(.*?)</th>", table) == ["Dzień", "Spalone kcal", "Aktywne", "Kroki", "Stan"]
    rows = [re.findall(r"<td[^>]*>(.*?)</td>", r) for r in table.split("<tbody>")[1].split("</tr>")]
    rows = [r for r in rows if r]
    assert len(rows) == 14
    assert rows[0] == [today.strftime("%d.%m"), "1100", "–", "–", "niepełny"]
    assert rows[1] == [(today - timedelta(days=1)).strftime("%d.%m"), "2500", "600", "7000", "pełny"]


def _body(weight: float | None, muscle: float | None, fat: float | None = None, back: int = 0) -> BodyRow:
    ts = int((datetime.now() - timedelta(days=back)).timestamp())
    return BodyRow(ts=ts, source="zepp", weight_kg=weight, fat_pct=fat, muscle_pct=muscle)


def test_body_chart_converts_muscle_kg_to_percent() -> None:
    svg = body_chart([_body(80.0, 60.0, back=1), _body(80.0, 40.0)])
    # 60 kg i 40 kg z 80 kg to 75% i 50%
    assert ">75.0<" in svg and ">50.0<" in svg and ">60.0<" not in svg


def test_body_chart_skips_muscle_without_weight() -> None:
    assert body_chart([_body(None, 60.0), _body(0.0, 60.0, back=1)]) == ""
    svg = body_chart([_body(None, 60.0, 20.0, back=1), _body(80.0, 40.0, 25.0)])
    assert svg.count("<circle") == 3  # dwa punkty tłuszczu, jeden mięśni
    assert ">50.0<" in svg and ">60.0<" not in svg


def test_history_table_shows_muscle_percent_and_kg(tmp_path: Path) -> None:
    c = _client(tmp_path)
    _store(tmp_path).add_body_measurements(
        1, [_body(80.0, 60.0, back=2), _body(None, 55.5, back=1), _body(80.0, None)]
    )
    table = c.get("/profile").text.split("30 ostatnich pomiarów")[1].split("</table>")[0]
    cells = [re.findall(r"<td>(.*?)</td>", r) for r in table.split("<tbody>")[1].split("</tr>")]
    assert [r[3] for r in cells if r] == ["–", "— (55.5 kg)", "75.0 (60.0 kg)"]
