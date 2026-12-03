"""Testy klienta Garmin. Cały ruch sieciowy jest fałszywy (szew: parametr ``http``); dane syntetyczne."""

import base64
import http.client
import io
import json
import urllib.error
import urllib.request
from datetime import date
from email.message import Message
from typing import Any

import pytest

from dieta import garmin
from dieta.garmin import (
    GarminAuthError,
    GarminDay,
    GarminError,
    GarminRateLimited,
    GarminToken,
    HttpResult,
)

KEY = "FAKE-KEY-0001"
TOKEN = "FAKE-TOKEN-ABC"
START = date(2030, 1, 1)
END = date(2030, 1, 3)


def _b64(obj: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def _jwt(claims: Any) -> str:
    return f"{_b64({'alg': 'none'})}.{_b64(claims)}.sig"


class Fake:
    """Zwraca kolejne odpowiedzi i zapamiętuje wywołania."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> HttpResult:
        self.calls.append({"method": method, "url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def R(status: int = 200, body: Any = "") -> HttpResult:  # noqa: N802
    text = body if isinstance(body, str) else json.dumps(body)
    return HttpResult(status, text)


def _day_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "calendarDate": "2030-01-02",
        "includesWellnessData": True,
        "calories": {"burnedTotal": 2500, "burnedActive": 400, "burnedResting": 2100},
        "movement": {"steps": {"value": 8000, "goal": 6500}},
        "intensityMinutes": {"moderate": 20, "vigorous": 5},
        "wellnessChronology": {"endTimestampLocal": "2030-01-02T23:59:00"},
    }
    row.update(overrides)
    return row


# --- token ------------------------------------------------------------------------------------------


def test_exchange_token_sends_apikey_and_reads_plain_body() -> None:
    exp_jwt = _jwt({"exp": 1900000000, "sub": "x"})
    fake = Fake(R(200, f"  {exp_jwt}\n"))
    tok = garmin.exchange_token(f"  {KEY}  ", http=fake)
    assert tok == GarminToken(token=exp_jwt, exp_ts=1900000000)
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == garmin.URL_TOKEN
    assert call["headers"] == {"Authorization": f"ApiKey {KEY}", "Accept": "*/*"}


def test_exchange_token_exp_none_when_not_jwt() -> None:
    assert garmin.exchange_token(KEY, http=Fake(R(200, TOKEN))).exp_ts is None


@pytest.mark.parametrize(
    "claims",
    [
        {"sub": "no-exp"},
        {"exp": "1900000000"},
        {"exp": True},
        ["not", "dict"],
    ],
)
def test_exchange_token_exp_none_for_bad_claims(claims: Any) -> None:
    raw = _jwt(claims)
    assert garmin.exchange_token(KEY, http=Fake(R(200, raw))).exp_ts is None


def test_exchange_token_exp_none_for_infinite_exp() -> None:
    payload = base64.urlsafe_b64encode(b'{"exp": Infinity}').decode().rstrip("=")
    raw = f"{_b64({'alg': 'none'})}.{payload}.sig"
    assert garmin.exchange_token(KEY, http=Fake(R(200, raw))).exp_ts is None


def test_exchange_token_exp_float_becomes_int() -> None:
    raw = _jwt({"exp": 1900000000.7})
    assert garmin.exchange_token(KEY, http=Fake(R(200, raw))).exp_ts == 1900000000


def test_exchange_token_exp_none_for_undecodable_segment() -> None:
    assert garmin.exchange_token(KEY, http=Fake(R(200, "a.!!!not-b64.c"))).exp_ts is None


@pytest.mark.parametrize("body", ["", "   \n", "tok en", "a\nb"])
def test_exchange_token_rejects_empty_or_whitespace_body(body: str) -> None:
    with pytest.raises(GarminError, match="^nieoczekiwana odpowiedź$"):
        garmin.exchange_token(KEY, http=Fake(R(200, body)))


@pytest.mark.parametrize("key", ["", "   ", "ab cd", "ab\tcd", "ab\ncd", "klucz-zażółć", "ab\x00"])
def test_exchange_token_rejects_bad_key_without_http(key: str) -> None:
    fake = Fake()
    with pytest.raises(GarminAuthError):
        garmin.exchange_token(key, http=fake)
    assert fake.calls == []


@pytest.mark.parametrize("status", [401, 403])
def test_exchange_token_auth_status(status: int) -> None:
    with pytest.raises(GarminAuthError) as info:
        garmin.exchange_token(KEY, http=Fake(R(status, "denied " + KEY)))
    assert str(status) in str(info.value)
    assert KEY not in repr(info.value)


def test_exchange_token_rate_limited() -> None:
    with pytest.raises(GarminRateLimited, match="429"):
        garmin.exchange_token(KEY, http=Fake(R(429, "slow down")))


@pytest.mark.parametrize("status", [302, 404, 500])
def test_exchange_token_other_status(status: int) -> None:
    with pytest.raises(GarminError, match=f"http {status}") as info:
        garmin.exchange_token(KEY, http=Fake(R(status, "body-secret")))
    assert not isinstance(info.value, (GarminAuthError, GarminRateLimited))
    assert "body-secret" not in repr(info.value)


def test_token_repr_hides_token() -> None:
    tok = GarminToken(token=TOKEN, exp_ts=None)
    assert TOKEN not in repr(tok)


def test_http_result_repr_hides_body() -> None:
    assert "BODY-SECRET" not in repr(HttpResult(200, "BODY-SECRET"))


# --- dzienne podsumowania ----------------------------------------------------------------------------


def test_daily_summaries_request_shape() -> None:
    fake = Fake(R(200, {"data": []}))
    assert garmin.daily_summaries(TOKEN, START, END, http=fake) == []
    call = fake.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == garmin.URL_SUMMARIES
    assert call["params"] == {"startDate": "2030-01-01", "endDate": "2030-01-03"}
    assert call["headers"] == {"Authorization": f"Bearer {TOKEN}"}


def test_daily_summaries_end_before_start_raises_without_http() -> None:
    fake = Fake()
    with pytest.raises(ValueError):
        garmin.daily_summaries(TOKEN, END, START, http=fake)
    assert fake.calls == []


def test_daily_summaries_maps_fields() -> None:
    fake = Fake(R(200, {"data": [_day_row()]}))
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=fake)
    assert day == GarminDay(
        date="2030-01-02",
        total_kcal=2500,
        active_kcal=400,
        bmr_kcal=2100,
        steps=8000,
        steps_goal=6500,
        active_minutes=25,
        wellness=True,
        data_until="2030-01-02T23:59:00",
    )


def test_daily_summaries_sorted_ascending() -> None:
    rows = [
        _day_row(calendarDate="2030-01-03"),
        _day_row(calendarDate="2030-01-01"),
        _day_row(calendarDate="2030-01-02"),
    ]
    days = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": rows})))
    assert [d.date for d in days] == ["2030-01-01", "2030-01-02", "2030-01-03"]


def test_daily_summaries_empty_list_is_ok() -> None:
    assert garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": []}))) == []


@pytest.mark.parametrize("body", ["not json", "[]", '{"data": {}}', '{"other": []}', '"text"'])
def test_daily_summaries_unexpected_shape(body: str) -> None:
    with pytest.raises(GarminError, match="^nieoczekiwana odpowiedź$"):
        garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, body)))


def test_daily_summaries_skips_bad_rows_but_keeps_good() -> None:
    rows = [
        "junk",
        None,
        _day_row(calendarDate="2030-13-40"),
        _day_row(calendarDate="2030-1-2"),
        _day_row(calendarDate=20300102),
        _day_row(calendarDate="2030-01-02"),
    ]
    days = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": rows})))
    assert [d.date for d in days] == ["2030-01-02"]


def test_daily_summaries_all_rows_skipped_is_error() -> None:
    rows = ["junk", {"calendarDate": "nope"}]
    with pytest.raises(GarminError, match="kształt wierszy"):
        garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": rows})))


@pytest.mark.parametrize("status", [401, 403])
def test_daily_summaries_auth_status(status: int) -> None:
    with pytest.raises(GarminAuthError):
        garmin.daily_summaries(TOKEN, START, END, http=Fake(R(status, "x")))


def test_daily_summaries_rate_limited() -> None:
    with pytest.raises(GarminRateLimited):
        garmin.daily_summaries(TOKEN, START, END, http=Fake(R(429, "x")))


def test_daily_summaries_other_status() -> None:
    with pytest.raises(GarminError, match="http 500"):
        garmin.daily_summaries(TOKEN, START, END, http=Fake(R(500, "x")))


def test_numbers_missing_null_bool_text_negative_are_none() -> None:
    row = _day_row(
        calories={"burnedTotal": None, "burnedActive": True, "burnedResting": "2100"},
        movement={"steps": {"value": -5}},
    )
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert (day.total_kcal, day.active_kcal, day.bmr_kcal, day.steps) == (None, None, None, None)


def test_numbers_nonfinite_are_none() -> None:
    row = _day_row(calories={"burnedTotal": float("inf"), "burnedActive": float("nan")})
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert day.total_kcal is None
    assert day.active_kcal is None


def test_float_rounded_and_zero_kept() -> None:
    row = _day_row(
        calories={"burnedTotal": 2499.6, "burnedActive": 0, "burnedResting": 0.4},
        movement={"steps": {"value": 0.0}},
        intensityMinutes={"moderate": 0, "vigorous": 0},
    )
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert day.total_kcal == 2500
    assert day.active_kcal == 0
    assert day.bmr_kcal == 0
    assert day.steps == 0
    assert day.active_minutes == 0


def test_missing_sections_are_none() -> None:
    row = {"calendarDate": "2030-01-02"}
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert day == GarminDay(
        date="2030-01-02",
        total_kcal=None,
        active_kcal=None,
        bmr_kcal=None,
        steps=None,
        steps_goal=None,
        active_minutes=None,
        wellness=False,
        data_until=None,
    )


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        (4610, 4610),
        (4609.6, 4610),
        (0, None),
        (0.4, None),
        (None, None),
        (-1, None),
        ("4610", None),
        (True, None),
    ],
)
def test_steps_goal_parsed_and_zero_means_missing(goal: Any, expected: int | None) -> None:
    row = _day_row(movement={"steps": {"value": 100, "goal": goal}})
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert (day.steps, day.steps_goal) == (100, expected)


def test_steps_goal_absent_is_none() -> None:
    row = _day_row(movement={"steps": {"value": 100}})
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert day.steps_goal is None


def test_non_dict_section_is_none() -> None:
    row = _day_row(calories="oops", movement=[1, 2], wellnessChronology=None)
    (day,) = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": [row]})))
    assert day.total_kcal is None
    assert day.steps is None
    assert day.data_until is None


def test_active_minutes_sum_of_present_fields() -> None:
    only_mod = _day_row(intensityMinutes={"moderate": 12})
    only_vig = _day_row(calendarDate="2030-01-03", intensityMinutes={"vigorous": 7})
    neither = _day_row(calendarDate="2030-01-01", intensityMinutes={})
    days = garmin.daily_summaries(
        TOKEN, START, END, http=Fake(R(200, {"data": [only_mod, only_vig, neither]}))
    )
    assert [d.active_minutes for d in days] == [None, 12, 7]


def test_wellness_flag_only_true_bool() -> None:
    rows = [
        _day_row(calendarDate="2030-01-01", includesWellnessData="true"),
        _day_row(calendarDate="2030-01-02", includesWellnessData=1),
        _day_row(calendarDate="2030-01-03", includesWellnessData=True),
    ]
    days = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": rows})))
    assert [d.wellness for d in days] == [False, False, True]


def test_data_until_kept_verbatim_or_none() -> None:
    rows = [
        _day_row(calendarDate="2030-01-01", wellnessChronology={"endTimestampLocal": "2030-01-01 23:00 +01"}),
        _day_row(calendarDate="2030-01-02", wellnessChronology={"endTimestampLocal": 12345}),
    ]
    days = garmin.daily_summaries(TOKEN, START, END, http=Fake(R(200, {"data": rows})))
    assert days[0].data_until == "2030-01-01 23:00 +01"
    assert days[1].data_until is None


# --- default_http ------------------------------------------------------------------------------------


class _Resp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]

    def close(self) -> None:
        self.closed = True


class _Opener:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.requests: list[urllib.request.Request] = []
        self.timeout: float | None = None

    def open(self, req: urllib.request.Request, timeout: float | None = None) -> Any:
        self.requests.append(req)
        self.timeout = timeout
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _headers() -> Message:
    return Message()


def test_default_http_success(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _Opener(_Resp(200, "zażółć".encode()))
    monkeypatch.setattr(garmin, "_OPENER", opener)
    result = garmin.default_http(
        "GET", "https://personal.connectapi.garmin.com/x", params={"a": "1"}, headers={"H": "v"}
    )
    assert result == HttpResult(200, "zażółć")
    assert opener.timeout == 20
    req = opener.requests[0]
    assert req.full_url == "https://personal.connectapi.garmin.com/x?a=1"
    assert req.get_method() == "GET"
    assert req.get_header("H") == "v"
    assert req.data is None


def test_default_http_no_redirect_handler() -> None:
    assert any(isinstance(h, garmin._NoRedirect) for h in garmin._OPENER.handlers)
    handler = garmin._NoRedirect()
    req = urllib.request.Request("https://personal.connectapi.garmin.com/x")
    assert handler.redirect_request(req, None, 302, "Found", _headers(), "https://evil.example/") is None


def test_default_http_redirect_returned_as_result(monkeypatch: pytest.MonkeyPatch) -> None:
    err = urllib.error.HTTPError(
        "https://personal.connectapi.garmin.com/x", 302, "Found", _headers(), io.BytesIO(b"moved")
    )
    monkeypatch.setattr(garmin, "_OPENER", _Opener(err))
    assert garmin.default_http("GET", "https://personal.connectapi.garmin.com/x") == HttpResult(302, "moved")


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
def test_default_http_error_status_as_result(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    err = urllib.error.HTTPError(
        "https://personal.connectapi.garmin.com/x", status, "err", _headers(), io.BytesIO(b"boom")
    )
    monkeypatch.setattr(garmin, "_OPENER", _Opener(err))
    assert garmin.default_http("GET", "https://personal.connectapi.garmin.com/x") == HttpResult(
        status, "boom"
    )


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.URLError("dns fail https://secret.example/"),
        TimeoutError("timed out"),
        ConnectionResetError(),
    ],
)
def test_default_http_network_error(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    monkeypatch.setattr(garmin, "_OPENER", _Opener(exc))
    with pytest.raises(GarminError, match="^błąd sieci$") as info:
        garmin.default_http("GET", "https://personal.connectapi.garmin.com/x")
    assert info.value.__cause__ is None
    assert "secret" not in repr(info.value)


def test_default_http_oversized_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(garmin, "_OPENER", _Opener(_Resp(200, b"x" * 5_000_001)))
    with pytest.raises(GarminError, match="odpowiedź za duża"):
        garmin.default_http("GET", "https://personal.connectapi.garmin.com/x")


@pytest.mark.parametrize("exc", [http.client.IncompleteRead(b"x"), ConnectionResetError()])
def test_default_http_broken_error_body_keeps_status(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    class _Broken(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise exc

    err = urllib.error.HTTPError(
        "https://personal.connectapi.garmin.com/x", 401, "err", _headers(), _Broken()
    )
    monkeypatch.setattr(garmin, "_OPENER", _Opener(err))
    assert garmin.default_http("GET", "https://personal.connectapi.garmin.com/x") == HttpResult(401, "")


def test_default_http_oversized_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
    err = urllib.error.HTTPError(
        "https://personal.connectapi.garmin.com/x", 500, "err", _headers(), io.BytesIO(b"x" * 5_000_001)
    )
    monkeypatch.setattr(garmin, "_OPENER", _Opener(err))
    with pytest.raises(GarminError, match="odpowiedź za duża"):
        garmin.default_http("GET", "https://personal.connectapi.garmin.com/x")


def test_default_http_is_used_when_no_http_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _Opener(_Resp(200, b"tok"))
    monkeypatch.setattr(garmin, "_OPENER", opener)
    tok = garmin.exchange_token(KEY)
    assert tok.token == "tok"
    assert opener.requests[0].get_header("Authorization") == f"ApiKey {KEY}"


@pytest.mark.parametrize("res", [R(401, "no " + TOKEN), R(429, TOKEN), R(500, TOKEN), R(200, TOKEN)])
def test_daily_summaries_errors_hide_token_and_url(res: HttpResult) -> None:
    with pytest.raises(GarminError) as info:
        garmin.daily_summaries(TOKEN, START, END, http=Fake(res))
    message = str(info.value)
    assert TOKEN not in message and "://" not in message and "garmin.com" not in message
