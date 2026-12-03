"""Trasy „Konto Garmin” (łączenie kluczem API, synchronizacja, rozłączenie) i „Zapis ważeń do Garmina”.

Każda trasa to POST + redirect 303 na stronę Profili z ``?garmin=<kod>[&n=<liczba>]&p=<osoba>``. Klucz API
nie trafia do adresów, odpowiedzi ani logów; tak samo e-mail, hasło i kod MFA zapisu (kody banera ``w_*``).
Sieć idzie w wątku (``to_thread``), wysyłka ważeń w tle.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import RedirectResponse, Response

from ..garmin_service import GarminService, Outcome
from ..garmin_write import GarminWriteService
from ..store import PERSON_IDS
from . import account

# kod → (rodzaj, tekst); patrz ``account.Banners``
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
    "w_ok": ("status", "Zalogowano. Wysyłka ważeń ruszyła w tle (zaległe mogą iść kilkanaście minut)."),
    "w_mfa": ("status", "Garmin wymaga kodu weryfikacyjnego — wpisz go poniżej (ważny 10 minut)."),
    "w_bad_login": ("alert", "Garmin odrzucił e-mail lub hasło."),
    "w_bad_code": ("alert", "Nie udało się potwierdzić kodu. Spróbuj ponownie albo zaloguj się od początku."),
    "w_expired": ("alert", "Logowanie wygasło. Zaloguj się od początku."),
    "w_rate": ("alert", "Garmin ogranicza liczbę prób. Spróbuj później."),
    "w_error": ("alert", "Nie udało się połączyć z Garminem. Spróbuj później."),
    "w_sending": ("status", "Wysyłka ważeń ruszyła w tle."),
    "w_busy": ("status", "Trwa inna wysyłka. Spróbuj ponownie, gdy się skończy."),
    "w_relogin": ("alert", "Zaloguj się ponownie, aby wysyłać ważenia."),
    "w_not_connected": ("alert", "Zapis do Garmina nie jest połączony."),
    "w_off": ("status", "Zapis do Garmina odłączony, tokeny usunięte."),
    "w_superseded": ("status", "Ta próba logowania została przerwana (nowsza próba albo odłączenie)."),
}


def banner(code: str, n: str, pid: str) -> dict[str, object] | None:
    found = account.banner(BANNERS, "Zsynchronizowano dni: {n}.", code, n, pid)
    if found is not None:
        found["write"] = code.startswith("w_")  # która sekcja pokazuje baner
    return found


def _redirect(person_id: int, out: Outcome) -> RedirectResponse:
    return account.redirect("garmin", person_id, out.code, out.n)


def make_garmin_router(service: GarminService, writer: GarminWriteService) -> APIRouter:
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

    # --- zapis ważeń: dwa segmenty przed akcją, jak wyżej (``account.redirect``) --------------

    def _logged_in(person_id: int, code: str) -> Response:
        if code == "w_ok":
            writer.start_push(person_id)
        return _redirect(person_id, Outcome(code))

    @router.post("/garmin-zapis/{person_id}/login")
    async def write_login(person_id: int, email: str = Form(""), password: str = Form("")) -> Response:
        _person(person_id)
        return _logged_in(person_id, await asyncio.to_thread(writer.login, person_id, email, password))

    @router.post("/garmin-zapis/{person_id}/mfa")
    async def write_mfa(person_id: int, code: str = Form("")) -> Response:
        _person(person_id)
        return _logged_in(person_id, await asyncio.to_thread(writer.mfa, person_id, code))

    @router.post("/garmin-zapis/{person_id}/wyslij")
    async def write_send(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, Outcome(await asyncio.to_thread(writer.send_now, person_id)))

    @router.post("/garmin-zapis/{person_id}/odlacz")
    async def write_disconnect(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, Outcome(await asyncio.to_thread(writer.disconnect, person_id)))

    return router
