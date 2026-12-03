"""Zapis ważeń z Zepp do Garmin Connect: logowanie dwuetapowe i wysyłka zaległych pomiarów.

E-mail i hasło nie są nigdzie zapisywane, stan MFA żyje tylko w pamięci procesu (``MFA_TTL_S``), w bazie
zostają tokeny. Metody ``login``, ``mfa``, ``push_pending`` blokują siecią (wysyłka zaległości: minuty).
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from . import push
from .garmin_write_client import (
    AuthFailed,
    GarminWriteClient,
    GarminWriteError,
    MfaChallenge,
    RateLimited,
    Rejected,
    WriteClient,
)
from .names import person_name
from .settings import Settings
from .store import PERSON_IDS, BodyRow, GarminWriteAccount, GarminWriteStatus, Store

MFA_TTL_S = 10 * 60
BACKFILL_S = 90 * 86_400
SPACING_S = 10

log = logging.getLogger(__name__)

Spawn = Callable[[Callable[[], None]], None]


def relogin_pushed_key(person_id: int) -> str:
    return f"garmin_write_relogin_pushed:{person_id}"


@dataclass(frozen=True)
class PushResult:
    """``ok`` | ``busy`` | ``stopped`` | ``not_connected`` | ``relogin`` | ``rate_limited`` | ``error``."""

    code: str
    sent: int = 0


@dataclass(frozen=True)
class GarminWriteView:
    """Dane dla szablonu: bez tokenów."""

    status: GarminWriteStatus | None
    mfa: bool
    sending: bool
    last_push_ts: int | None
    sent: int
    waiting: int
    last_error: str | None


@dataclass(frozen=True)
class _Pending:
    challenge: MfaChallenge
    expires: float


def _spawn_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="garmin-write", daemon=True).start()


def _since(account: GarminWriteAccount) -> int:
    return account.linked_ts - BACKFILL_S


def _fields(row: BodyRow) -> dict[str, float | None]:
    return {
        "weight": row.weight_kg,
        "percent_fat": row.fat_pct,
        "percent_hydration": row.water_pct,
        "bone_mass": row.bone_kg,
        "muscle_mass": row.muscle_pct,  # mimo nazwy kolumny to kg
        "visceral_fat_rating": row.visceral,
        "basal_met": row.bmr_kcal,
        "bmi": row.bmi,
        "metabolic_age": row.metabolic_age,
    }


def _error_text(exc: GarminWriteError) -> str:
    if isinstance(exc, AuthFailed):
        return f"odrzucone uwierzytelnienie: {exc}"
    if isinstance(exc, RateLimited):
        return f"limit zapytań Garmina: {exc}"
    return f"nieudana wysyłka: {exc}"


class GarminWriteService:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        *,
        client: WriteClient | None = None,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], object] | None = None,
        sender: push.Sender = push.send,
        spawn: Spawn = _spawn_thread,
    ) -> None:
        self._store = store
        self._settings = settings
        self._client = client or GarminWriteClient()
        self._now = now
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._sender = sender
        self._spawn = spawn
        self._push_lock = threading.Lock()  # jeden przebieg wysyłki naraz w procesie
        self._state_lock = threading.RLock()
        self._pending: dict[int, _Pending] = {}
        # Rośnie przy każdym logowaniu i odłączeniu: spóźniona odpowiedź Garmina niczego nie zapisuje.
        self._generation = dict.fromkeys(PERSON_IDS, 0)

    def stop(self) -> None:
        """Zamykanie aplikacji: przerywa czekanie między wysyłkami."""
        self._stop.set()

    # --- widok ---------------------------------------------------------------------------------

    def view(self, person_id: int) -> GarminWriteView:
        account = self._store.garmin_write_account(person_id)
        return GarminWriteView(
            status=account.status if account else None,
            mfa=self._challenge(person_id) is not None,
            sending=self._push_lock.locked(),
            last_push_ts=account.last_push_ts if account else None,
            sent=self._store.garmin_pushed_count(person_id),
            waiting=self._store.garmin_pending_count(person_id, _since(account)) if account else 0,
            last_error=account.last_error if account else None,
        )

    # --- logowanie -----------------------------------------------------------------------------

    def _challenge(self, person_id: int) -> _Pending | None:
        with self._state_lock:
            pending = self._pending.get(person_id)
            if pending is not None and self._now() >= pending.expires:
                del self._pending[person_id]
                return None
            return pending

    def _save_login(self, person_id: int, tokens: str) -> None:
        old = self._store.garmin_write_account(person_id)
        self._store.save_garmin_write_account(
            GarminWriteAccount(
                person_id=person_id,
                tokens_json=tokens,
                status="linked",
                last_error=None,
                linked_ts=old.linked_ts if old else int(self._now()),
                last_push_ts=old.last_push_ts if old else None,
            )
        )
        self._store.set_meta(relogin_pushed_key(person_id), "")

    def _login_failure(self, person_id: int, exc: GarminWriteError, auth_code: str) -> str:
        log.warning("garmin zapis, logowanie: osoba %s → %s", person_id, exc)
        if isinstance(exc, AuthFailed):
            return auth_code
        return "w_rate" if isinstance(exc, RateLimited) else "w_error"

    def login(self, person_id: int, email: str, password: str) -> str:
        email = email.strip()
        if not email or not password:
            return "w_bad_login"
        with self._state_lock:
            self._pending.pop(person_id, None)
            self._generation[person_id] += 1
            generation = self._generation[person_id]
        try:
            result = self._client.login(email, password)
        except GarminWriteError as exc:
            return self._login_failure(person_id, exc, "w_bad_login")
        with self._state_lock:
            if self._generation[person_id] != generation:
                return "w_superseded"
            if isinstance(result, MfaChallenge):
                self._pending[person_id] = _Pending(result, self._now() + MFA_TTL_S)
                return "w_mfa"
            self._save_login(person_id, result)
        return "w_ok"

    def mfa(self, person_id: int, code: str) -> str:
        pending = self._challenge(person_id)
        if pending is None:
            return "w_expired"
        code = code.strip()
        if not code:
            return "w_bad_code"
        try:
            tokens = self._client.resume(pending.challenge, code)
        except GarminWriteError as exc:
            return self._login_failure(person_id, exc, "w_bad_code")  # stan zostaje: można ponowić
        with self._state_lock:
            if self._pending.get(person_id) is not pending:
                return "w_expired"
            del self._pending[person_id]
            self._save_login(person_id, tokens)
        return "w_ok"

    def disconnect(self, person_id: int) -> str:
        with self._state_lock:
            self._pending.pop(person_id, None)
            self._generation[person_id] += 1
            self._store.delete_garmin_write_account(person_id)
            self._store.set_meta(relogin_pushed_key(person_id), "")
        return "w_off"

    # --- wysyłka -------------------------------------------------------------------------------

    def push_pending(self, person_id: int, *, wait: bool = False) -> PushResult:
        if not self._push_lock.acquire(blocking=wait):
            return PushResult("busy")
        try:
            return self._push(person_id)
        finally:
            self._push_lock.release()

    def _push(self, person_id: int) -> PushResult:
        account = self._store.garmin_write_account(person_id)
        if account is None:
            return PushResult("not_connected")
        if account.status == "relogin":
            return PushResult("relogin")
        tokens = account.tokens_json
        rows = self._store.garmin_pending_weights(person_id, _since(account))
        if not rows:
            if account.last_error is None:
                return PushResult("ok")  # bez zbędnego zapisu (unieważniałby cache)
            return self._finish(person_id, tokens, 0)
        try:
            session = self._client.open(tokens)
        except GarminWriteError as exc:
            return self._fail(person_id, tokens, tokens, exc, 0)
        sent = 0
        rejected: Rejected | None = None
        for index, row in enumerate(rows):
            if index:
                self._sleep(SPACING_S)
            if self._stop.is_set():
                return PushResult("stopped", sent)
            current = self._store.garmin_write_account(person_id)
            if current is None or current.tokens_json != tokens:  # odłączone albo zalogowane od nowa
                return PushResult("not_connected", sent)
            when = datetime.fromtimestamp(row.ts).astimezone().isoformat()
            try:
                session.upload(when, _fields(row))
                fresh = session.tokens()
            except Rejected as exc:
                rejected = exc  # jeden zły pomiar nie blokuje nowszych; zostaje w kolejce
                fresh = self._tokens_of(session.tokens, tokens)  # mogły się już obrócić
                if self._fail(person_id, tokens, fresh, exc, sent).code == "not_connected":
                    return PushResult("not_connected", sent)
                tokens = fresh
                continue
            except GarminWriteError as exc:
                return self._fail(person_id, tokens, self._tokens_of(session.tokens, tokens), exc, sent)
            if not self._store.record_garmin_weight_push(
                person_id, row.ts, int(self._now()), expected_tokens=tokens, tokens=fresh
            ):
                return PushResult("not_connected", sent)
            tokens = fresh
            sent += 1
        if rejected is not None:
            return self._fail(person_id, tokens, self._tokens_of(session.tokens, tokens), rejected, sent)
        return self._finish(person_id, tokens, sent)

    @staticmethod
    def _tokens_of(read: Callable[[], str], fallback: str) -> str:
        """Tokeny po nieudanej wysyłce: refresh token mógł się już obrócić, więc też je zapisujemy."""
        try:
            return read()
        except GarminWriteError:
            return fallback

    def _finish(self, person_id: int, tokens: str, sent: int) -> PushResult:
        saved = self._store.set_garmin_write_result(
            person_id,
            expected_tokens=tokens,
            tokens=tokens,
            status="linked",
            last_error=None,
        )
        return PushResult("ok" if saved else "not_connected", sent)

    def _fail(
        self, person_id: int, expected: str, tokens: str, exc: GarminWriteError, sent: int
    ) -> PushResult:
        auth = isinstance(exc, AuthFailed)
        saved = self._store.set_garmin_write_result(
            person_id,
            expected_tokens=expected,
            tokens=tokens,
            status="relogin" if auth else "linked",
            last_error=_error_text(exc),
        )
        if not saved:
            return PushResult("not_connected", sent)
        if auth:
            return PushResult("relogin", sent)
        return PushResult("rate_limited" if isinstance(exc, RateLimited) else "error", sent)

    # --- w tle ---------------------------------------------------------------------------------

    def push_and_notify(self, person_id: int, *, wait: bool = False) -> PushResult:
        """Wysyłka zaległości; utratę logowania zgłasza jednym pushem (ponawianym, gdy nie wyszedł)."""
        result = self.push_pending(person_id, wait=wait)
        if result.code in ("rate_limited", "error", "relogin"):
            log.warning("garmin zapis: osoba %s → %s", person_id, result.code)
        account = self._store.garmin_write_account(person_id)
        if account is None or account.status != "relogin":
            return result
        name = person_name(self._store, self._settings, person_id)
        message = f"Zaloguj ponownie zapis do Garmina — {name}"
        push.notify_once(self._store, self._settings, relogin_pushed_key(person_id), message, self._sender)
        return result

    def _guarded(self, person_id: int, *, wait: bool = False) -> None:
        try:
            self.push_and_notify(person_id, wait=wait)
        except Exception as exc:  # noqa: BLE001 — tło nie ginie po cichu; bez treści wyjątku (tokeny)
            frames = " <- ".join(
                f"{f.filename}:{f.lineno} {f.name}" for f in reversed(traceback.extract_tb(exc.__traceback__))
            )
            log.error("garmin zapis: osoba %s → %s\n%s", person_id, type(exc).__name__, frames)
            self._record_unexpected(person_id, type(exc).__name__)

    def _record_unexpected(self, person_id: int, kind: str) -> None:
        """Błąd widoczny też w Profilach; nieudany zapis (np. zablokowana baza) tylko w logu."""
        try:
            account = self._store.garmin_write_account(person_id)
            if account is not None:
                self._store.set_garmin_write_result(
                    person_id,
                    expected_tokens=account.tokens_json,
                    tokens=account.tokens_json,
                    status=account.status,
                    last_error=f"nieoczekiwany błąd ({kind})",
                )
        except Exception as exc:  # noqa: BLE001
            log.error("garmin zapis: nie zapisano błędu osoby %s (%s)", person_id, type(exc).__name__)

    def run_all(self) -> None:
        for person_id in PERSON_IDS:
            self._guarded(person_id)

    def start_push(self, person_id: int) -> None:
        # Czeka na trwającą wysyłkę (np. drugiej osoby), zamiast zgubić start do następnego przebiegu Zepp.
        self._spawn(lambda: self._guarded(person_id, wait=True))

    def send_now(self, person_id: int) -> str:
        account = self._store.garmin_write_account(person_id)
        if account is None:
            return "w_not_connected"
        if account.status == "relogin":
            return "w_relogin"
        if self._push_lock.locked():
            return "w_busy"
        self.start_push(person_id)
        return "w_sending"
