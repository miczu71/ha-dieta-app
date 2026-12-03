"""Wspólne dla sekcji kont (Zepp, Garmin): baner z parametrów zapytania i powrót na stronę Profili."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlencode

from fastapi.responses import RedirectResponse

# kod → (rodzaj, tekst); rodzaj „status” = role="status", „alert” = role="alert"
Banners = Mapping[str, tuple[str, str]]


def _is_number(raw: str) -> bool:
    return raw.isascii() and raw.isdigit() and len(raw) <= 6


def banner(banners: Banners, ok_count_text: str, code: str, n: str, pid: str) -> dict[str, object] | None:
    """Nieznany kod → ``None`` (nic z zapytania nie trafia do HTML). ``ok_count_text`` ma pole ``{n}``."""
    entry = banners.get(code)
    if entry is None:
        return None
    kind, text = entry
    if code == "ok" and _is_number(n):
        text = ok_count_text.format(n=int(n))
    return {"kind": kind, "text": text, "pid": int(pid) if _is_number(pid) else 0}


def redirect(section: str, person_id: int, code: str, n: int | None) -> RedirectResponse:
    # Adres względny od katalogu POST-a (/<sekcja>/<id>/): dwa segmenty w górę =
    # strona Profili (też pod Ingress).
    query = {section: code}
    if n is not None:
        query["n"] = str(n)
    query["p"] = str(person_id)
    return RedirectResponse("../../profile?" + urlencode(query), status_code=303)
