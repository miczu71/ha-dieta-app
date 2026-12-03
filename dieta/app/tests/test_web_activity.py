"""E16c: historia Garmina w Profilach (wykresy, tabela 14 dni) i „mięśnie” z Zepp w kg."""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from dieta.settings import Settings
from dieta.store import ActivityDay, BodyRow, Store
from dieta.web.app import build_card, create_app
from dieta.web.chart import activity_chart, body_chart, kcal_level, rolling_median, steps_level

DAY = date(2026, 11, 20)


def _day(
    day: date,
    total: int | None = 2400,
    steps: int | None = 9000,
    *,
    wellness: bool = True,
    complete: bool = True,
    active: int | None = 600,
    goal: int | None = None,
) -> ActivityDay:
    return ActivityDay(day, total, active, 1800, steps, 45, wellness, "23:59", complete, 0, goal)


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
    days = [_day(today - timedelta(days=i), 2500, 7000, goal=8000) for i in range(1, 20)]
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
    assert 'class="dz-table dz-table--words"' in table
    headers = ["Dzień", "Spalone kcal", "Aktywne", "Kroki", "Cel", "Stan"]
    assert re.findall(r"<th>(.*?)</th>", table) == headers
    rows = [re.findall(r"<td[^>]*>(.*?)</td>", r) for r in table.split("<tbody>")[1].split("</tr>")]
    rows = [r for r in rows if r]
    assert len(rows) == 14
    assert rows[0] == [today.strftime("%d.%m"), "1100", "–", "–", "–", "niepełny"]
    assert rows[1] == [(today - timedelta(days=1)).strftime("%d.%m"), "2500", "600", "7000", "8000", "pełny"]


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


def _history(end: date, n: int, kcal: int) -> list[ActivityDay]:
    """n kolejnych pełnych dni przed ``end`` (bez niego) z tą samą wartością kcal."""
    return [_day(end - timedelta(days=i), kcal) for i in range(1, n + 1)]


def _chart_with_history(rows: list[ActivityDay]) -> str:
    """Wykres samych ``rows``; przed nimi 60 pełnych dni po 2000 kcal tylko do mediany."""
    first = min(r.day for r in rows)
    return activity_chart([*_history(first, 60, 2000), *rows], first)


def _tips(svg: str) -> list[str]:
    return re.findall(r'<text [^>]*class="wc-tip"[^>]*>(.*?)</text>', svg)


def test_steps_level_boundaries_are_integer_exact() -> None:
    assert steps_level(2299, 4600) == 1  # 2299*2 = 4598 < 4600
    assert steps_level(2300, 4600) == 2  # dokładnie 50%
    assert steps_level(4599, 4600) == 2
    assert steps_level(4600, 4600) == 3  # dokładnie 100%
    assert steps_level(9000, 4600) == 3
    assert steps_level(5000, None) is None
    assert steps_level(5000, 0) is None


def test_kcal_level_boundaries_are_integer_exact() -> None:
    assert kcal_level(1799, 2000) == 1  # 1799*100 < 2000*90
    assert kcal_level(1800, 2000) == 2  # dokładnie 90%
    assert kcal_level(2200, 2000) == 2  # dokładnie 110%
    assert kcal_level(2201, 2000) == 3
    assert kcal_level(2500, None) is None


def test_rolling_median_needs_14_complete_days_in_window() -> None:
    rows13 = [*_history(DAY, 13, 2000), _day(DAY, 2000)]
    assert rolling_median(rows13) == {}  # 13 < 14 → brak mediany dla żadnego dnia
    med = rolling_median([*_history(DAY, 14, 2000), _day(DAY, 2000)])
    assert med.get(DAY) == 2000
    assert DAY - timedelta(days=1) not in med  # w oknie dnia d-1 tylko 13 dni


def test_rolling_median_window_excludes_day_itself_and_older_than_28() -> None:
    # 14 dni w oknie: mediana 2000; dwa dni spoza okna (d-29, d-30) z 50000 zmieniłyby ją na 3000
    window = [_day(DAY - timedelta(days=i), 1000 if i <= 7 else 3000) for i in range(1, 15)]
    outside = [_day(DAY - timedelta(days=29), 50000), _day(DAY - timedelta(days=30), 50000)]
    med = rolling_median([*window, *outside, _day(DAY, 9999)])
    assert med[DAY] == 2000


def test_rolling_median_ignores_incomplete_and_no_watch_days() -> None:
    rows = [*_history(DAY, 13, 2000), _day(DAY, 2000)]
    rows += [_day(DAY - timedelta(days=14), 2000, complete=False)]
    rows += [_day(DAY - timedelta(days=15), 2000, wellness=False)]
    assert rolling_median(rows).get(DAY) is None
    rows.append(_day(DAY - timedelta(days=16), 2000))
    assert rolling_median(rows).get(DAY) == 2000


def test_rolling_median_even_count_uses_middle_average() -> None:
    rows = [_day(DAY - timedelta(days=i), 1000 if i <= 7 else 3000) for i in range(1, 15)]
    assert rolling_median([*rows, _day(DAY, 2400)])[DAY] == 2000


def test_kcal_bars_get_levels_and_tooltips_vs_median() -> None:
    rows = [_day(DAY - timedelta(days=2), 2000), _day(DAY - timedelta(days=1), 2500), _day(DAY, 1500)]
    kcal, _ = _svgs(_chart_with_history(rows))
    assert _bars(kcal) == ["wc-bar wc-l2", "wc-bar wc-l3", "wc-bar wc-l1"]
    assert _tips(kcal) == [
        "18.11 · 2000 kcal (+0% vs mediana)",
        "19.11 · 2500 kcal (+25% vs mediana)",
        "20.11 · 1500 kcal (-25% vs mediana)",
    ]


def test_kcal_without_median_stays_neutral() -> None:
    kcal, _ = _svgs(activity_chart([_day(DAY - timedelta(days=1), 2500), _day(DAY, 1500)]))
    assert _bars(kcal) == ["wc-bar", "wc-bar"]
    assert _tips(kcal) == ["19.11 · 2500 kcal", "20.11 · 1500 kcal"]


def test_partial_day_has_no_level_and_no_median_suffix() -> None:
    rows = [_day(DAY - timedelta(days=1), 2500), _day(DAY, 2500, complete=False)]
    kcal, _ = _svgs(_chart_with_history(rows))
    assert _bars(kcal) == ["wc-bar wc-l3", "wc-bar wc-bar-partial"]
    assert _tips(kcal)[1] == "20.11 · 2500 kcal (niepełny)"


def test_steps_levels_and_goal_tooltips() -> None:
    rows = [
        _day(DAY - timedelta(days=2), 2400, 2299, goal=4600),
        _day(DAY - timedelta(days=1), 2400, 4600, goal=4600),
        _day(DAY, 2400, 4210, goal=4610),
        _day(DAY - timedelta(days=3), 2400, 1000),  # bez celu → neutralny
    ]
    _, steps = _svgs(activity_chart(rows))
    assert _bars(steps) == ["wc-bar wc-l1", "wc-bar wc-l3", "wc-bar wc-l2", "wc-bar"]  # kolejność wejścia
    assert _tips(steps)[2] == "20.11 · kroki 4210 / cel 4610 (91%)"
    assert _tips(steps)[3] == "17.11 · kroki 1000"


def test_tooltip_percent_never_contradicts_level_at_boundary() -> None:
    _, steps = _svgs(activity_chart([_day(DAY, 2400, 4599, goal=4600)]))
    assert _tips(steps) == ["20.11 · kroki 4599 / cel 4600 (99%)"]
    for value, tip in ((2201, "+11%"), (1799, "-11%"), (2200, "+10%"), (1800, "-10%")):
        kcal, _ = _svgs(_chart_with_history([_day(DAY, value)]))
        assert _tips(kcal) == [f"20.11 · {value} kcal ({tip} vs mediana)"]


def test_captions_explain_neutral_bars() -> None:
    html = activity_chart([_day(DAY, 2000, 5000)])
    assert "szary: brak mediany" in html and "szary: brak celu" in html


def test_steps_goal_line_is_stepwise_and_breaks_on_gaps() -> None:
    contiguous = [_day(DAY - timedelta(days=i), 2400, 5000, goal=4600) for i in (2, 1, 0)]
    _, steps = _svgs(activity_chart(contiguous))
    assert steps.count('class="wc-ref"') == 1
    ref = re.search(r'<path d="([^"]*)" class="wc-ref"', steps)
    assert ref and ref.group(1).count("M") == 1
    assert ref.group(1).count("L") == 5
    gapped = [_day(DAY - timedelta(days=2), 2400, 5000, goal=4600), _day(DAY, 2400, 5000, goal=4600)]
    _, steps = _svgs(activity_chart(gapped))
    ref = re.search(r'<path d="([^"]*)" class="wc-ref"', steps)
    assert ref and ref.group(1).count("M") == 2


def test_goal_line_covers_scale() -> None:
    _, steps = _svgs(activity_chart([_day(DAY, 5000, 5000, goal=20000)]))
    assert ">20000<" in steps


def test_median_line_is_drawn_for_days_with_median() -> None:
    rows = [_day(DAY - timedelta(days=1), 2500), _day(DAY, 2000)]
    kcal, _ = _svgs(_chart_with_history(rows))
    assert kcal.count('class="wc-ref"') == 1
    assert ">2500<" in kcal  # skala obejmuje linię i słupki


def test_legend_escapes_angle_brackets_and_keeps_partial_note() -> None:
    rows = [_day(DAY - timedelta(days=1), 2500, 2000, goal=4600), _day(DAY, 2000, complete=False)]
    html = activity_chart(rows)
    assert "&lt;50%" in html and "&gt;110%" in html
    assert "≥100%" in html
    assert "<50%" not in html and ">110%" not in html
    assert html.count("dzień niepełny") == 2


def test_card_median_uses_history_beyond_90_day_window(tmp_path: Path) -> None:
    store = _store(tmp_path)
    today = date.today()
    # dzień d = dzisiaj-80 mieści się w oknie wykresu; jego mediana (okno d-28..d-1) leży poza 90 dniami
    old = [_day(today - timedelta(days=i), 2000) for i in range(95, 109)]
    store.upsert_activity_days(1, [*old, _day(today - timedelta(days=80), 2500)])
    card = build_card(store, _settings(tmp_path), 1)
    assert "2500 kcal (+25% vs mediana)" in card.activity_chart
    assert all(r.day >= today - timedelta(days=89) for r in card.activity_rows)
