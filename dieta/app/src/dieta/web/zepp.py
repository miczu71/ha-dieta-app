"""Trasy „Konto Zepp” (łączenie, kod e-mail, wybór członka, synchronizacja, rozłączenie).

Każda trasa to POST + redirect 303 na stronę Profili z ``?zepp=<kod>[&n=<liczba>]&p=<osoba>``. Hasło,
e-mail, kod ani tokeny nie trafiają do adresów ani do odpowiedzi. Sieć idzie w wątku (``to_thread``).
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import RedirectResponse, Response

from ..store import PERSON_IDS
from ..zepp_service import Outcome, ZeppService
from . import account

# kod → (rodzaj, tekst); patrz ``account.Banners``
BANNERS: dict[str, tuple[str, str]] = {
    "otp": ("status", "Xiaomi wymaga kodu. Kliknij „Wyślij kod”, potem wpisz kod z e-maila."),
    "sent": ("status", "Kod weryfikacyjny wysłany e-mailem."),
    "ok": ("status", "Połączono z Zepp."),
    "wrong_code": ("alert", "Zły kod weryfikacyjny."),
    "login_failed": ("alert", "Logowanie nie powiodło się. Sprawdź e-mail i hasło."),
    "expired": ("alert", "Sesja wygasła — połącz ponownie."),
    "error": ("alert", "Nie udało się połączyć z Zepp. Spróbuj później."),
    "disconnected": ("status", "Konto Zepp rozłączone (historia pomiarów zostaje)."),
}


def banner(code: str, n: str, pid: str) -> dict[str, object] | None:
    return account.banner(BANNERS, "Zaimportowano nowych pomiarów: {n}.", code, n, pid)


def _redirect(person_id: int, out: Outcome) -> RedirectResponse:
    return account.redirect("zepp", person_id, out.code, out.n)


def make_zepp_router(service: ZeppService) -> APIRouter:
    router = APIRouter()

    def _person(person_id: int) -> int:
        if person_id not in PERSON_IDS:
            raise HTTPException(404)
        return person_id

    @router.post("/zepp/{person_id}/start")
    async def start(person_id: int, email: str = Form(""), password: str = Form("")) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.start, person_id, email, password))

    @router.post("/zepp/{person_id}/send")
    async def send(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.send, person_id))

    @router.post("/zepp/{person_id}/verify")
    async def verify(person_id: int, code: str = Form("")) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.verify, person_id, code))

    @router.post("/zepp/{person_id}/member")
    async def member(person_id: int, fuid: str = Form("")) -> Response:
        _person(person_id)
        try:
            chosen = int(fuid)
        except ValueError:
            return _redirect(person_id, Outcome("error"))
        return _redirect(person_id, await asyncio.to_thread(service.member, person_id, chosen))

    @router.post("/zepp/{person_id}/sync")
    async def sync(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.sync, person_id))

    @router.post("/zepp/{person_id}/disconnect")
    async def disconnect(person_id: int) -> Response:
        _person(person_id)
        return _redirect(person_id, await asyncio.to_thread(service.disconnect, person_id))

    return router
