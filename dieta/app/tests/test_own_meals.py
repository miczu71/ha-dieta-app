"""Własne posiłki: składniki, wartości i walidacja wpisu (bez HTTP i bez sieci)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from dieta import dictionary, own_meals
from dieta.estimate import NutritionSeed, load_nutrition_seed
from dieta.nutrition_lookup import NutritionValue, fill_ingredient_nutrition
from dieta.own_meals import (
    LineInput,
    Submitted,
    Values,
    _nutrition_writes,
    check_line,
    check_previews,
    check_values,
    describe,
    line_totals,
    parse_number,
    ready_to_save,
    resolve,
    sum_totals,
)
from dieta.settings import Settings
from dieta.store import Store


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "dieta.db")


@pytest.fixture
def seed() -> NutritionSeed:
    return load_nutrition_seed()


def _table_only(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
    found: dict[int, NutritionValue] = {}
    fill_ingredient_nutrition(items, seed, None, None, found.__setitem__)
    return found


def _forbidden(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
    raise AssertionError(f"lookup nie powinien być wołany: {items}")


def test_parse_number_accepts_comma_and_rejects_garbage() -> None:
    assert parse_number("1,5") == 1.5
    assert parse_number(" 10 ") == 10.0
    assert parse_number("abc") is None
    assert parse_number("nan") is None
    assert parse_number("inf") is None


def test_check_line_limits() -> None:
    assert check_line("jajko", 3, "szt") is None
    assert check_line("jajko", 0, "szt") is not None
    assert check_line("jajko", 5001, "g") is not None
    assert check_line("jajko", 3, "ml") is not None
    assert check_line("x" * 81, 1, "g") is not None
    assert check_line("   ", 1, "g") is not None


def test_check_values_limits() -> None:
    ok = {"kcal": 143.0, "protein": 12.5, "carbs": 0.7, "fat": 9.5, "piece_g": 60.0}
    assert check_values(**ok) is None
    assert check_values(**{**ok, "kcal": 901.0}) is not None
    assert check_values(**{**ok, "protein": 101.0}) is not None
    assert check_values(**{**ok, "piece_g": 0.0}) is not None
    assert check_values(**{**ok, "piece_g": 2001.0}) is not None


def test_resolve_prefers_db_row_and_never_calls_lookup(store: Store, seed: NutritionSeed) -> None:
    ing = store.upsert_ingredient("jajko", None)
    store.save_ingredient_nutrition(
        ing,
        kcal=143.0,
        protein=12.5,
        carbs=0.7,
        fat=None,
        piece_g=60.0,
        source="table",
        confidence="high",
        status="approved",
    )
    [p] = resolve(store, seed, [LineInput("Jajko", 3, "szt")], _forbidden)
    assert (p.origin, p.name, p.in_db) == ("db", "jajko", True)
    assert ing in store.ingredient_names()
    assert p.values == Values(143.0, 12.5, 0.7, 0.0, 60.0)  # makro None liczy się jak 0


def test_resolve_unknown_uses_lookup_and_writes_nothing(store: Store, seed: NutritionSeed) -> None:
    def fake(items: Sequence[tuple[int, str]], seed: NutritionSeed) -> Mapping[int, NutritionValue]:
        return {
            key: NutritionValue(
                kcal=250.0,
                protein=5.0,
                carbs=30.0,
                fat=12.0,
                piece_g=None,
                source="off",
                confidence="high",
                status="auto",
            )
            for key, _name in items
        }

    [p] = resolve(store, seed, [LineInput("płatki owsiane błyskawiczne", 50, "g")], fake)
    assert (p.origin, p.values.kcal, p.source) == ("lookup", 250.0, "off")
    assert store.ingredient_nutrition() == {} and store.ingredient_names() == {}
    assert not ready_to_save([p])  # automat trzeba najpierw pokazać


def test_three_eggs_and_butter_scenario(store: Store, seed: NutritionSeed) -> None:
    lines = [LineInput("jajko", 3, "szt"), LineInput("masło", 10, "g")]
    previews = resolve(store, seed, lines, _table_only)
    totals = sum_totals(previews)
    egg = seed.find("jajko")
    butter = seed.find("masło")
    assert egg is not None and butter is not None
    expected_kcal = egg[1].kcal * (3 * (egg[1].piece_g or 0)) / 100 + butter[1].kcal * 10 / 100
    assert totals.kcal == pytest.approx(expected_kcal)
    assert [p.name for p in previews] == ["jajka", "masło"]


def test_existing_ingredient_without_values_keeps_its_name(store: Store, seed: NutritionSeed) -> None:
    store.upsert_ingredient("jajko", None)
    [p] = resolve(store, seed, [LineInput("Jajko", 1, "szt")], _table_only)
    assert (p.name, p.origin) == ("jajko", "lookup")


def test_submitted_values_skip_lookup_only_for_the_same_name(store: Store, seed: NutritionSeed) -> None:
    shown = Values(100.0, 1.0, 2.0, 3.0, None)
    sub = Submitted("xyzzy", shown, shown, "off", "high")
    [p] = resolve(store, seed, [LineInput("Xyzzy", 100, "g", sub)], _forbidden)
    assert (p.origin, p.changed, p.values) == ("form", False, shown)
    [renamed] = resolve(store, seed, [LineInput("plugh", 100, "g", sub)], _table_only)
    assert renamed.origin == "none"


def test_correction_applies_to_both_rows_of_the_same_ingredient(store: Store, seed: NutritionSeed) -> None:
    shown = Values(100.0, 1.0, 2.0, 3.0, None)
    fixed = Submitted("xyzzy", Values(200.0, 1.0, 2.0, 3.0, None), shown, "off", "high")
    same = Submitted("xyzzy", shown, shown, "off", "high")
    lines = [LineInput("xyzzy", 100, "g", same), LineInput("xyzzy", 100, "g", fixed)]
    previews = resolve(store, seed, lines, _forbidden)
    assert sum_totals(previews).kcal == pytest.approx(400.0)


def test_corrections_of_different_fields_merge_and_same_field_conflicts(
    store: Store, seed: NutritionSeed
) -> None:
    shown = Values(100.0, 1.0, 2.0, 3.0, None)

    def line(unit: str, values: Values) -> LineInput:
        return LineInput("xyzzy", 1, unit, Submitted("xyzzy", values, shown, "off", "high"))

    # wiersz w g nie ma pola wagi sztuki: sama waga z drugiego wiersza nie jest konfliktem
    lines = [line("g", Values(150.0, 1.0, 2.0, 3.0, None)), line("szt", Values(150.0, 1.0, 2.0, 3.0, 50.0))]
    previews = resolve(store, seed, lines, _forbidden)
    assert check_previews(previews) is None
    assert {p.values for p in previews} == {Values(150.0, 1.0, 2.0, 3.0, 50.0)}

    lines = [line("g", Values(150.0, 1.0, 2.0, 3.0, None)), line("g", Values(160.0, 1.0, 2.0, 3.0, None))]
    assert check_previews(resolve(store, seed, lines, _forbidden)) is not None


def test_unknown_without_value_blocks_save(store: Store, seed: NutritionSeed) -> None:
    previews = resolve(store, seed, [LineInput("xyzzy niewiadoma", 100, "g")], _table_only)
    assert line_totals(previews[0]) is None
    assert not ready_to_save(previews)


def test_szt_without_piece_g_blocks_save(store: Store, seed: NutritionSeed) -> None:
    previews = resolve(store, seed, [LineInput("xyzzy niewiadoma", 2, "szt")], _table_only)
    assert not ready_to_save(previews)


def test_totals_sum_over_lines(store: Store, seed: NutritionSeed) -> None:
    ing = store.upsert_ingredient("ser", None)
    store.save_ingredient_nutrition(
        ing,
        kcal=100.0,
        protein=10.0,
        carbs=1.0,
        fat=5.0,
        piece_g=None,
        source="manual",
        confidence="high",
        status="approved",
    )
    previews = resolve(store, seed, [LineInput("ser", 200, "g")], _table_only)
    totals = sum_totals(previews)
    assert totals.kcal == pytest.approx(200.0)
    assert totals.protein == pytest.approx(20.0)


def _ask(reply: list[dict[str, object]] | None, calls: list[list[str]] | None = None) -> dictionary.AskFn:
    def ask(names: list[str]) -> list[dict[str, object]] | None:
        if calls is not None:
            calls.append(names)
        return reply

    return ask


def test_describe_returns_lines_in_grams() -> None:
    calls: list[list[str]] = []
    reply: list[dict[str, object]] = [
        {"skladnik": "  jajko   kurze ", "gramy": 180},
        {"skladnik": "masło", "gramy": 10.5},
    ]
    result = describe("  3 jajka\r\nna\tmaśle\x00\u200b ", _ask(reply, calls))
    assert calls == [["3 jajka na maśle"]]
    assert result.lines == [LineInput("jajko kurze", 180.0, "g"), LineInput("masło", 10.5, "g")]
    assert (result.skipped, result.error) == (0, None)


def test_describe_does_not_cut_the_description_to_prompt_safe_length() -> None:
    calls: list[list[str]] = []
    describe("a" * 300, _ask([{"skladnik": "ryż", "gramy": 1}], calls))
    assert calls == [["a" * 300]]


@pytest.mark.parametrize("text", ["", "   \n ", "\x00\x01", "a" * 301])
def test_describe_rejects_bad_text_without_asking(text: str) -> None:
    calls: list[list[str]] = []
    result = describe(text, _ask([], calls))
    assert calls == []
    assert result.lines == [] and result.error


@pytest.mark.parametrize(
    "item",
    [
        {"skladnik": "", "gramy": 10},
        {"skladnik": "   ", "gramy": 10},
        {"skladnik": 5, "gramy": 10},
        {"gramy": 10},
        {"skladnik": "x" * 81, "gramy": 10},
        {"skladnik": "ser"},
        {"skladnik": "ser", "gramy": "10"},
        {"skladnik": "ser", "gramy": True},
        {"skladnik": "ser", "gramy": None},
        {"skladnik": "ser", "gramy": 0},
        {"skladnik": "ser", "gramy": -3},
        {"skladnik": "ser", "gramy": 0.001},
        {"skladnik": "ser", "gramy": 5001},
        {"skladnik": "ser", "gramy": float("nan")},
        {"skladnik": "ser", "gramy": float("inf")},
        {"skladnik": "ser", "gramy": 10**400},
    ],
)
def test_describe_skips_bad_item_and_counts_it(item: dict[str, object]) -> None:
    result = describe("kanapka", _ask([item, {"skladnik": "masło", "gramy": 5000}]))
    assert result.lines == [LineInput("masło", 5000.0, "g")]
    assert (result.skipped, result.error) == (1, None)


def test_describe_drops_unprintable_characters_from_names() -> None:
    result = describe("kanapka", _ask([{"skladnik": "ser\ud800\x00 żółty", "gramy": 10}]))
    assert [line.name for line in result.lines] == ["ser żółty"]


def test_describe_limits_line_count() -> None:
    reply: list[dict[str, object]] = [{"skladnik": f"s{i}", "gramy": 1} for i in range(23)]
    result = describe("dużo", _ask(reply))
    assert len(result.lines) == 20 and result.skipped == 3


@pytest.mark.parametrize("reply", [None, [], [{"skladnik": "ser", "gramy": -1}]])
def test_describe_without_usable_answer_is_an_error_asked_once(
    reply: list[dict[str, object]] | None,
) -> None:
    calls: list[list[str]] = []
    result = describe("kanapka", _ask(reply, calls))
    assert result.lines == [] and result.error and len(calls) == 1


def test_describe_error_for_unavailable_ai_differs_from_empty_answer() -> None:
    assert describe("x", _ask(None)).error != describe("x", _ask([])).error


def test_default_describer_needs_llm_and_uses_short_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare = Settings(data_dir=tmp_path, log_level="info", dev=True)
    assert own_meals.default_describer(bare) is None

    seen: list[float] = []

    def fake_urlopen(req: object, timeout: float) -> None:
        seen.append(timeout)
        raise OSError("brak sieci")

    monkeypatch.setattr(dictionary.urllib.request, "urlopen", fake_urlopen)
    configured = Settings(
        data_dir=tmp_path, log_level="info", dev=True, llm_url="http://llm.local:3003", llm_key="K"
    )
    ask = own_meals.default_describer(configured)
    assert ask is not None and ask(["kanapka"]) is None
    other = dictionary.llm_ask_from(configured)
    assert other is not None and other(["mleko"]) is None
    assert seen == [60, dictionary.LLM_TIMEOUT_S]


def test_longer_name_is_not_replaced_by_a_shorter_ingredient(store: Store, seed: NutritionSeed) -> None:
    ing = store.upsert_ingredient("mleko", None)
    store.save_ingredient_nutrition(
        ing, kcal=46, protein=3.3, carbs=4.8, fat=1.5, piece_g=None,
        source="table", confidence="high", status="auto",
    )  # fmt: skip
    (preview,) = resolve(store, seed, [LineInput("mleko owsiane", 200, "g")], own_meals.no_fill)
    assert (preview.name, preview.origin, preview.in_db) == ("mleko owsiane", "none", False)


@pytest.mark.parametrize(("confidence", "status"), [("high", "auto"), ("low", "pending")])
def test_unsure_lookup_value_waits_for_approval(
    store: Store, seed: NutritionSeed, confidence: str, status: str
) -> None:
    values = Values(100, 1, 2, 3)
    sub = Submitted("xyzzy", values, values, "llm", confidence)
    previews = resolve(store, seed, [LineInput("xyzzy", 100, "g", sub)], _forbidden)
    (write,) = own_meals._nutrition_writes(store, previews)
    assert write.status == status


def test_cleared_piece_weight_of_known_ingredient_is_saved_as_empty(
    store: Store, seed: NutritionSeed
) -> None:
    ing = store.upsert_ingredient("jajko", None)
    store.save_ingredient_nutrition(
        ing,
        kcal=143.0,
        protein=12.5,
        carbs=0.7,
        fat=10.0,
        piece_g=60.0,
        source="table",
        confidence="high",
        status="approved",
    )
    shown = Values(143.0, 12.5, 0.7, 10.0, 60.0)  # waga sztuki pokazana w formularzu
    cleared = Values(143.0, 12.5, 0.7, 10.0, None)  # użytkownik wyczyścił pole
    line = LineInput("jajko", 3, "g", Submitted("jajko", cleared, shown))
    [p] = resolve(store, seed, [line], _forbidden)
    assert p.changed
    [write] = _nutrition_writes(store, [p])
    assert write.piece_g is None


def test_untouched_piece_weight_from_db_is_not_written_back(store: Store, seed: NutritionSeed) -> None:
    ing = store.upsert_ingredient("jajko", None)
    store.save_ingredient_nutrition(
        ing,
        kcal=143.0,
        protein=12.5,
        carbs=0.7,
        fat=10.0,
        piece_g=60.0,
        source="table",
        confidence="high",
        status="approved",
    )
    [p] = resolve(store, seed, [LineInput("jajko", 3, "szt")], _forbidden)
    assert _nutrition_writes(store, [p]) == []


def test_describe_names_skipped_items_and_cut_lines() -> None:
    reply: list[dict[str, object]] = [
        {"skladnik": "  ser\x00  żółty ", "gramy": 0},
        {"skladnik": "x" * 81, "gramy": 5},
        {"skladnik": "masło", "gramy": 10},
        {"skladnik": "a" * 200, "gramy": -1},
        {"gramy": 3},
    ]
    result = describe("kanapka", _ask(reply))
    assert result.lines == [LineInput("masło", 10.0, "g")]
    assert (result.skipped, result.skipped_names) == (4, ("ser żółty", "x" * 80, "a" * 80))


def test_describe_names_lines_cut_by_limit() -> None:
    reply: list[dict[str, object]] = [{"skladnik": f"s{i}", "gramy": 1} for i in range(22)]
    result = describe("dużo", _ask(reply))
    assert (result.skipped, result.skipped_names) == (2, ("s20", "s21"))


def test_default_filler_sets_request_deadline_and_short_llm_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}

    def fake_fill(
        items: object, seed: object, off: object, ask: object, save: object, **kwargs: object
    ) -> None:
        seen.update(kwargs)

    def fake_llm(settings: object, prompt: str = "", timeout: float = 0) -> None:
        seen["timeout"] = timeout

    monkeypatch.setattr(own_meals, "fill_ingredient_nutrition", fake_fill)
    monkeypatch.setattr(own_meals, "llm_ask_from", fake_llm)
    monkeypatch.setattr(own_meals, "make_off_fetch", lambda: lambda url: "")
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    own_meals.default_filler(settings)([], load_nutrition_seed())
    assert seen == {"deadline_s": 20, "timeout": 30}
