"""Ekrany „Dziś” (odhaczanie posiłków), „Wpis” (własny posiłek/przekąska) i „Bilans”.

Reguły są w ``realization`` i ``own_meals``. Każda zmiana to POST + redirect 303 na ``dzis?dzien=…&notice=…``
(ścieżka względna, bo ingress HA). Tutaj walidujemy parametry formularza (data, stan, liczby z przecinkiem),
a okno edycji, status planu i migawki liczy serwis. Formularz wpisu działa bez JavaScriptu.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import astuple
from datetime import date, timedelta
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .. import own_meals as om
from .. import plan_service as svc
from .. import planner
from .. import realization as rz
from ..estimate import load_nutrition_seed
from ..names import person_name
from ..settings import Settings
from ..store import PERSON_IDS, EntryItem, MealTemplate, Store, TemplateItem
from .kupujemy import queue_size

MIN_YEAR, MAX_YEAR = 2000, 2100  # poza zakresem timedelta(±1 dzień) mogłoby przepełnić datę
STATUS_BY_STATE = {"zjedzone": "eaten", "pominiete": "skipped", "zamiennik": "substitute"}

NOTICE_TEXT = {
    rz.NOTICE_OK: "Zapisano.",
    rz.NOTICE_NO_PLAN: "Brak zatwierdzonego planu na ten tydzień.",
    rz.NOTICE_NOT_APPROVED: "Zatwierdź plan tygodnia, zanim odhaczysz posiłki.",
    rz.NOTICE_OUT_OF_WINDOW: "Poza oknem edycji (dziś i 7 dni wstecz).",
    rz.NOTICE_NO_MEAL: "Ta osoba nie ma w tym dniu posiłku do odhaczenia.",
    rz.NOTICE_BAD: "Nieprawidłowe żądanie, nic nie zmieniono.",
}

# Pola wiersza składnika w formularzu wpisu (w HTML z numerem wiersza na końcu). ``dla`` = składnik, dla
# którego pokazano wartości; ``o*`` = wartości pierwotne.
VALUE_FIELDS = ("kcal", "b", "w", "t", "szt")  # kolejność jak w ``om.Values``
ORIGINAL_FIELDS = tuple(f"o{f}" for f in VALUE_FIELDS)
ROW_FIELDS = ("nazwa", "ilosc", "jm", "dla", *VALUE_FIELDS, *ORIGINAL_FIELDS, "zrodlo", "pewnosc")
MIN_ROWS, MORE_ROWS = 3, 3
SOURCE_TEXT = {"table": "z tabeli", "off": "z Open Food Facts", "llm": "szacunek AI", "manual": "ręczne"}

Row = dict[str, str]


def _strict_day(raw: str) -> date | None:
    try:
        day = date.fromisoformat(raw) if raw else None
    except ValueError:
        return None
    return day if day is not None and MIN_YEAR <= day.year <= MAX_YEAR else None


def _number(raw: str) -> tuple[bool, float | None]:
    """Pusty tekst → (True, None); liczba (przecinek lub kropka) → (True, wartość); reszta → (False, None)."""
    if not raw.strip():
        return True, None
    value = om.parse_number(raw)
    return value is not None, value


def _int(raw: str) -> int | None:
    return int(raw) if raw.isdecimal() and len(raw) < 12 else None


def _fmt(value: float | None, places: int = 2) -> str:
    return "" if value is None else f"{round(value, places):.10g}".replace(".", ",")


def _blank_row() -> Row:
    return {**dict.fromkeys(ROW_FIELDS, ""), "jm": "g", "info": ""}


def _read_rows(data: dict[str, str]) -> list[Row]:
    """Wiersze formularza; o jeden więcej niż limit, żeby nadmiar dał błąd zamiast zniknąć."""
    return [
        {**{f: data.get(f"{f}{i}", "") for f in ROW_FIELDS}, "info": ""}
        for i in range(om.MAX_LINES + 1)
        if f"nazwa{i}" in data
    ]


def _filled(row: Row) -> bool:
    return bool(row["nazwa"].strip() or row["ilosc"].strip())


def _values(row: Row, prefix: str = "") -> om.Values | None:
    """Wartości z pól wiersza; None, gdy któreś pole nie jest liczbą."""
    parsed = [_number(row[prefix + f]) for f in VALUE_FIELDS]
    if not all(ok for ok, _ in parsed):
        return None
    return om.Values(*(value for _, value in parsed))


def _lines(rows: Sequence[Row]) -> tuple[list[om.LineInput], str | None]:
    lines: list[om.LineInput] = []
    for row in filter(_filled, rows):
        name, amount = row["nazwa"].strip(), om.parse_number(row["ilosc"])
        error = om.check_line(name, amount, row["jm"])
        if error is not None or amount is None:
            return [], f"{name}: {error}" if name else error
        submitted = None
        if row["dla"]:
            values, original = _values(row), _values(row, "o")
            if values is None or original is None:
                return [], f"{name}: wartości muszą być liczbami."
            submitted = om.Submitted(row["dla"], values, original, row["zrodlo"], row["pewnosc"])
        lines.append(om.LineInput(name, amount, row["jm"], submitted))
    return lines, om.check_count(len(lines))


def _show(row: Row, p: om.Preview) -> None:
    """Przepisuje podgląd do pól wiersza (rozpoznana nazwa, wartości, pierwotne, opis źródła)."""
    row["dla"] = p.name
    shown, original = astuple(p.values), astuple(p.original)
    for field, value, before in zip(VALUE_FIELDS, shown, original, strict=True):
        # wpis użytkownika wraca bez zaokrąglania; niezmienione pole musi być równe pierwotnemu
        row[field] = _fmt(value) if value == before else _fmt(value, 8)
        row["o" + field] = _fmt(before)
    row["zrodlo"] = p.source or ""
    row["pewnosc"] = p.confidence or ""
    if p.changed:
        info = "poprawione ręcznie"
    elif p.origin == "db":
        info = "z bazy"
    elif p.source is not None:
        info = SOURCE_TEXT[p.source] + (" (niepewne)" if p.confidence == "low" else "")
    else:
        info = "brak danych, wpisz wartości"
    total = om.line_totals(p)
    if total is not None:
        info += f" · {total.kcal:.0f} kcal"
    elif p.unit == "szt" and p.values.kcal is not None:
        info += " · podaj wagę sztuki"
    row["info"] = info


def _row(item: EntryItem | TemplateItem | om.LineInput, places: int = 2) -> Row:
    return {**_blank_row(), "nazwa": item.name, "ilosc": _fmt(item.amount, places), "jm": item.unit}


def _stored_rows(items: Sequence[EntryItem | TemplateItem | om.LineInput], places: int = 2) -> list[Row]:
    """Wiersze zapisanych pozycji plus puste do uzupełnienia."""
    rows = [_row(i, places) for i in items]
    return rows + [_blank_row() for _ in range(max(MIN_ROWS - len(rows), 1))]


def _show_all(rows: Sequence[Row], previews: Sequence[om.Preview]) -> None:
    """Podglądy idą w kolejności wypełnionych wierszy."""
    for row, preview in zip(filter(_filled, rows), previews, strict=True):
        _show(row, preview)


async def _form_data(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


def _base(request: Request, store: Store, section: str) -> dict[str, object]:
    return {
        "version": request.app.state.version,
        "queue_size": queue_size(store),
        "section": section,
        "root": "",
    }


def make_dzis_router(
    settings: Settings, store: Store, templates: Jinja2Templates, fill: om.Filler | None = None
) -> APIRouter:
    router = APIRouter()
    lookup = fill or om.default_filler(settings)
    describer = om.default_describer(settings)
    seed = load_nutrition_seed()

    def go(day: date, notice: str, prefix: str = "../") -> Response:
        params = urlencode({"dzien": day.isoformat(), "notice": notice})
        return RedirectResponse(f"{prefix}dzis?{params}", status_code=303)

    def wpis_page(
        request: Request,
        day: date,
        person: int,
        slot: str,
        snack_id: int | None,
        rows: list[Row],
        *,
        error: str = "",
        totals: om.Totals | None = None,
        also: bool = False,
        multiplier: str = "1",
        template_name: str = "",
        loaded: str = "",
        message: str = "",
        description: str = "",
        root: str = "",
    ) -> Response:
        other = next(pid for pid in PERSON_IDS if pid != person)
        return templates.TemplateResponse(
            request,
            "wpis.html",
            {
                **_base(request, store, "dzis"),
                "page_title": "Wpis",
                "day": day,
                "day_name": svc.DAY_NAMES[day.weekday()],
                "person": person,
                "label": person_name(store, settings, person),
                "other_label": person_name(store, settings, other),
                "slot": slot,
                "slot_label": "Przekąska" if slot == om.SNACK else planner.SLOT_NAMES_PL[slot],
                "snack_id": snack_id,
                "rows": rows,
                "can_add": len(rows) < om.MAX_LINES,
                "ingredients": list(store.ingredient_names().values()),
                "error": error,
                "totals": totals,
                "also": also,
                "multiplier": multiplier,
                "template_name": template_name,
                "loaded": loaded,
                "message": message,
                "can_describe": describer is not None,
                "description": description,
                "max_description": om.MAX_DESCRIPTION_CHARS,
                "root": root,
                "saved": om.order_templates(store.own_meals(), slot),
            },
        )

    def same_template(loaded: str, typed: str) -> bool:
        return om.clean_name(loaded).casefold() == om.clean_name(typed).casefold()

    def find_template(raw: str) -> MealTemplate | None:
        meal_id = _int(raw)
        return next((t for t in store.own_meals() if t.id == meal_id), None)

    def check_target(
        dzien: str, osoba: str, slot: str, raw_id: str, prefix: str = "../"
    ) -> tuple[date, int, int | None] | Response:
        """(dzień, osoba, id przekąski), gdy wpis jest dozwolony; inaczej przekierowanie z powodem."""
        today = date.today()
        day = _strict_day(dzien)
        if day is None or (raw_id and _int(raw_id) is None):
            return go(day or today, rz.NOTICE_BAD, prefix)
        person = _int(osoba) or 0
        snack_id = _int(raw_id) if slot == om.SNACK else None
        notice, target = rz.entry_target(store, settings, day, person, slot, today, snack_id=snack_id)
        if target is None:
            return go(day, notice, prefix)
        return day, person, snack_id

    @router.get("/wpis")
    def entry_page(
        request: Request,
        dzien: str = "",
        osoba: str = "",
        slot: str = "",
        id: str = "",
        szablon: str = "",
    ) -> Response:
        checked = check_target(dzien, osoba, slot, id, "")
        if isinstance(checked, Response):
            return checked
        day, person, snack_id = checked
        if szablon:
            template = find_template(szablon)
            if template is None:
                return go(day, rz.NOTICE_BAD, "")
            rows = _stored_rows(store.own_meal_items(template.id), 8)
            return wpis_page(
                request, day, person, slot, snack_id, rows, template_name=template.name, loaded=template.name
            )
        if slot != om.SNACK:
            items = store.meal_log_items(day, person, slot)
        else:
            items = [] if snack_id is None else store.snack_items(snack_id)
        return wpis_page(request, day, person, slot, snack_id, _stored_rows(items))

    @router.post("/wpis")
    def save_entry(request: Request, data: Annotated[dict[str, str], Depends(_form_data)]) -> Response:
        today = date.today()
        slot = data.get("slot", "")
        checked = check_target(data.get("dzien", ""), data.get("osoba", ""), slot, data.get("id", ""), "")
        if isinstance(checked, Response):
            return checked
        day, person, snack_id = checked
        action = data.get("akcja", "")
        also = data.get("tez") == "1"
        multiplier = data.get("mnoznik", "1")
        rows = _read_rows(data) or [_blank_row()]
        template_name = data.get("nazwa_szablonu", "")
        # szablon wczytany przez „Wczytaj” albo zapisany przed chwilą
        loaded = data.get("wczytany_szablon", "")

        description = data.get("opis", "")
        notice_skipped = ""

        def page(error: str = "", totals: om.Totals | None = None, message: str = "") -> Response:
            return wpis_page(
                request,
                day,
                person,
                slot,
                snack_id,
                rows,
                error=error,
                totals=totals,
                also=also,
                multiplier=multiplier,
                template_name=template_name,
                loaded=loaded,
                message=message or notice_skipped,
                description=description,
            )

        if action == "wiecej":
            rows += [_blank_row() for _ in range(min(MORE_ROWS, om.MAX_LINES - len(rows)))]
            return page()
        if action == "opisz":
            if describer is None:
                return page("Opis posiłku jest wyłączony: AI nie jest skonfigurowane.")
            described = om.describe(description, describer)
            if described.error is not None:
                return page(described.error)
            filled = [row for row in rows if _filled(row)]
            added = described.lines[: max(om.MAX_LINES - len(filled), 0)]
            skipped = described.skipped + len(described.lines) - len(added)
            names = [*described.skipped_names, *(line.name for line in described.lines[len(added) :])]
            if skipped:
                listed = f" ({', '.join(names)})" if names else ""
                notice_skipped = f"Pominięto pozycji z opisu: {skipped}{listed}."
            if added:
                rows = filled + [_row(line) for line in added]
                description = ""
        lines, error = _lines(rows)
        if error is not None:
            return page(error)
        previews = om.resolve(store, seed, lines, lookup)
        _show_all(rows, previews)
        totals = om.sum_totals(previews)
        if action not in ("zapisz", "szablon"):
            return page(om.check_previews(previews) or "", totals)
        error = om.check_previews(previews)
        if error is None and not om.ready_to_save(previews):
            error = "Nic nie zapisano. Sprawdź wartości, uzupełnij braki i zapisz ponownie."
        if error is not None:
            return page(error, totals)
        if action == "szablon":
            error = om.save_template(store, template_name, slot, previews)
            if error is not None:
                return page(error, totals)
            template_name = loaded = om.clean_name(template_name)
            # wiersze od nowa z bazy, żeby kolejne poprawki liczyły się od zapisanych wartości
            lines = [om.LineInput(p.name, p.amount, p.unit) for p in previews]
            _show_all(rows, om.resolve(store, seed, lines, om.no_fill))
            return page(totals=totals, message=f"Zapisano szablon „{template_name}”.")
        factor = None
        if also:
            factor = om.parse_number(multiplier or "1")
            if factor is None:
                return page("Mnożnik musi być liczbą.", totals)
        result = om.save(
            store,
            settings,
            day,
            person,
            slot,
            previews,
            today,
            snack_id=snack_id,
            also_multiplier=factor,
            # tytuł z szablonu tylko, gdy w polu nadal jest wczytana nazwa (wielkość liter bez znaczenia)
            title=om.saved_template_name(store, loaded) if same_template(loaded, template_name) else None,
        )
        if result.error is not None:
            return page(result.error, totals)
        if result.notice != rz.NOTICE_OK and result.person_id != person:
            who = person_name(store, settings, result.person_id)
            return page(f"Nic nie zapisano. {who}: {NOTICE_TEXT[result.notice]}", totals)
        return go(day, result.notice, "")

    @router.post("/dzis/szablon")
    def log_template(
        request: Request,
        dzien: str = Form(""),
        osoba: str = Form(""),
        slot: str = Form(""),
        id: str = Form(""),
        szablon: str = Form(""),
        mnoznik: str = Form(""),
    ) -> Response:
        """Wpis z szablonu jednym POST-em; wartości tylko z bazy, bez zapisu do słownika."""
        today = date.today()
        checked = check_target(dzien, osoba, slot, id)
        if isinstance(checked, Response):
            return checked
        day, person, snack_id = checked
        template = find_template(szablon)
        factor = om.parse_number(mnoznik.strip() or "1")
        if template is None or factor is None or not 0 < factor <= om.MAX_MULTIPLIER:
            return go(day, rz.NOTICE_BAD)
        lines = om.template_lines(store.own_meal_items(template.id), factor)
        previews = om.resolve(store, seed, lines, om.no_fill)
        result = om.save(
            store, settings, day, person, slot, previews, today, snack_id=snack_id, title=template.name
        )
        if result.error is None:
            return go(day, result.notice)
        rows = _stored_rows(lines, 8)
        _show_all(rows, previews)
        return wpis_page(
            request,
            day,
            person,
            slot,
            snack_id,
            rows,
            error=f"Nic nie zapisano (szablon „{template.name}”). {result.error}",
            totals=om.sum_totals(previews),
            # bez nazwy szablonu: wiersze są już przemnożone i „Zapisz jako szablon” nie może go nadpisać
            root="../",
        )

    @router.post("/wpis/usun-szablon")
    def delete_template(
        dzien: str = Form(""),
        osoba: str = Form(""),
        slot: str = Form(""),
        id: str = Form(""),
        szablon: str = Form(""),
    ) -> Response:
        checked = check_target(dzien, osoba, slot, id)
        if isinstance(checked, Response):
            return checked
        day, person, snack_id = checked
        template = find_template(szablon)
        if template is None or not store.delete_own_meal(template.id):
            return go(day, rz.NOTICE_BAD)
        params = {"dzien": day.isoformat(), "osoba": person, "slot": slot}
        if snack_id is not None:
            params["id"] = snack_id
        return RedirectResponse(f"../wpis?{urlencode(params)}", status_code=303)

    @router.post("/dzis/usun-przekaske")
    def delete_snack(dzien: str = Form(""), osoba: str = Form(""), id: str = Form("")) -> Response:
        today = date.today()
        day = _strict_day(dzien)
        snack_id = _int(id)
        if day is None or snack_id is None:
            return go(day or today, rz.NOTICE_BAD)
        return go(day, rz.delete_snack(store, day, _int(osoba) or 0, snack_id, today).notice)

    @router.get("/dzis")
    def dzis_page(request: Request, dzien: str = "", notice: str = "") -> Response:
        today = date.today()
        day = _strict_day(dzien) or today
        view = rz.day_log(store, settings, day, today)
        labels = [person_name(store, settings, pid) for pid in PERSON_IDS]
        saved = store.own_meals()
        slots = []
        for slot in planner.DISPLAY_SLOTS:
            meal = next((m for m in view.meals if m.slot == slot), None)
            own = [o for o in view.own if o.slot == slot]
            if meal is not None or own:
                slots.append((slot, meal, own))
        return templates.TemplateResponse(
            request,
            "dzis.html",
            {
                **_base(request, store, "dzis"),
                "page_title": "Dziś",
                "v": view,
                "slots": slots,
                "saved": {s: om.order_templates(saved, s) for s in (*planner.SLOTS, om.SNACK)},
                "is_today": day == today,
                "week": svc.monday(day),
                "prev_day": day - timedelta(days=1),
                "next_day": day + timedelta(days=1),
                "day_name": svc.DAY_NAMES[day.weekday()],
                "labels": labels,
                "pids": PERSON_IDS,
                "notice_text": NOTICE_TEXT.get(notice, ""),
            },
        )

    @router.post("/dzis/odhacz")
    def log_meal(
        dzien: str = Form(""),
        osoba: str = Form(""),
        slot: str = Form(""),
        stan: str = Form(""),
        nazwa: str = Form(""),
        kcal: str = Form(""),
        bialko: str = Form(""),
        tluszcz: str = Form(""),
        wegle: str = Form(""),
    ) -> Response:
        today = date.today()
        day = _strict_day(dzien)
        if day is None:
            return go(today, rz.NOTICE_BAD)
        person = int(osoba) if osoba.isdecimal() and len(osoba) < 4 else 0
        if stan == "reset":
            return go(day, rz.clear(store, day, person, slot, today).notice)
        status = STATUS_BY_STATE.get(stan)
        ok_kcal, kcal_value = _number(kcal)
        ok_protein, protein = _number(bialko)
        ok_fat, fat = _number(tluszcz)
        ok_carbs, carbs = _number(wegle)
        if status is None or not (ok_kcal and ok_protein and ok_fat and ok_carbs):
            return go(day, rz.NOTICE_BAD)
        out = rz.mark(
            store,
            settings,
            day,
            person,
            slot,
            status,
            today,
            name=nazwa,
            kcal=kcal_value,
            protein=protein,
            fat=fat,
            carbs=carbs,
        )
        return go(day, out.notice)

    @router.get("/bilans")
    def bilans_page(request: Request, tydzien: str = "") -> Response:
        today = date.today()
        week = svc.monday_of(tydzien if _strict_day(tydzien) else "", today)
        view = rz.week_balance(store, settings, week, today)
        return templates.TemplateResponse(
            request,
            "bilans.html",
            {
                **_base(request, store, "bilans"),
                "page_title": "Bilans",
                "v": view,
            },
        )

    return router
