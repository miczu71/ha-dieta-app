"""Trasy „Konto Garmin” (łączenie kluczem API, synchronizacja, rozłączenie).

Każda trasa to POST + redirect 303 na stronę główną z ``?garmin=<kod>[&n=<liczba>]&p=<osoba>``. Klucz API
nie trafia do adresów, odpowiedzi ani logów. Sieć idzie w wątku (``to_thread``).
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import RedirectResponse, Response

from ..garmin_service import GarminService, Outcome
from ..store import PERSON_IDS

# kod → (rodzaj, tekst); rodzaj „status” = role="status", „alert” = role="alert"
BANNERS: dict[str, tuple[str, str]] = {
    "ok": ("status", "Połączono z Garminem."),
    "bad_key": ("alert", "Klucz odrzucony. Sprawdź, czy wkleiłeś cały klucz i czy nie wygasł."),
    "rate_limited": ("alert", "Garmin ogranicza liczbę zapytań. Spróbuj później."),
    "error": ("alert", "Nie udało się pobrać danych z Garmina. Spróbuj później."),
    "reconnect": ("alert", "Klucz do odnowienia — wklej nowy."),
    "not_connected": ("alert", "Konto Garmin nie jest połączone."),
    "disconnected": ("status", "Konto Garmin rozłączone (historia dni zostaje)."),
    "tdee_on": ("status", "Cel liczony z TDEE Garmina (gdy jest dość danych)."),
    "tdee_off": ("status", "Cel liczony z aktywności w profilu (BMR × PAL)."),
}


def _is_number(raw: str) -> bool:
    return raw.isascii() and raw.isdigit() and len(raw) <= 6


def banner(code: str, n: str, pid: str) -> dict[str, object] | None:
    """Baner z parametrów zapytania; nieznany kod → ``None`` (nic z zapytania nie trafia do HTML)."""
    entry = BANNERS.get(code)
    if entry is None:
        return None
    kind, text = entry
    if code == "ok" and _is_number(n):
        text = f"Zsynchronizowano dni: {int(n)}."
    return {
        "kind": kind,
        "text": text,
        "pid": int(pid) if pid.isascii() and pid.isdigit() and len(pid) <= 6 else 0,
    }


def _redirect(person_id: int, out: Outcome) -> RedirectResponse:
    # Adres względny od katalogu POST-a (/garmin/<id>/): dwa segmenty w górę =
    # strona główna (też pod Ingress).
    query = {"garmin": out.code}
    if out.n is not None:
        query["n"] = str(out.n)
    query["p"] = str(person_id)
    return RedirectResponse("../../?" + urlencode(query), status_code=303)


def make_garmin_router(service: GarminService) -> APIRouter:
    router = APIRouter()

    def _person(person_id: int) -> int:
        if person_id not in PERSON_IDS:
            raise HTTPException(404)
        return person_id

    @router.post("/garmin/{person_id}/connect")
    async def connect(person_id: int, api_key: str = Form("")) -> Response:
        _person(person_id)
        if not api_key.strip():
            return _redirect(person_id, Outcome("bad_key"))
        return _redirect(person_id, await asyncio.to_thread(service.connect, person_id, api_key))

    @router.post("/garmin/{person_id}/sync")
    async def sync(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.sync, person_id))

    @router.post("/garmin/{person_id}/disconnect")
    async def disconnect(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.disconnect, person_id))

    @router.post("/garmin/{person_id}/tdee")
    async def tdee(person_id: int, use_tdee: str = Form("")) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.set_use_tdee, person_id, bool(use_tdee)))

    return router
