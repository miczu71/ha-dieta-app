"""Adapter nad ``garminconnect``: mapowanie błędów i format wywołań. Fałszywa biblioteka, bez sieci."""

import json
import logging
import struct
from datetime import datetime
from typing import Any

import pytest
import requests
from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from dieta.garmin_write_client import (
    AuthFailed,
    GarminWriteClient,
    MfaChallenge,
    RateLimited,
    Rejected,
    WriteError,
)

LEAK = "SYNTH-LIBRARY-MESSAGE"
WHEN = "2026-12-01T07:30:00+01:00"


class _Response:
    def __init__(self, status: int) -> None:
        self.status_code = status

    def __bool__(self) -> bool:  # jak requests.Response dla 4xx
        return self.status_code < 400


def _http(status: int) -> GarminConnectConnectionError:
    error = GarminConnectConnectionError(LEAK)
    error.response = _Response(status)
    return error


def _raw(status: int) -> Exception:
    return requests.exceptions.HTTPError(LEAK, response=_Response(status))  # type: ignore[arg-type]


ERRORS = [
    (GarminConnectAuthenticationError(LEAK), AuthFailed),
    (_http(401), AuthFailed),
    (_http(403), AuthFailed),
    (_raw(401), AuthFailed),
    (GarminConnectTooManyRequestsError(LEAK), RateLimited),
    (_http(429), RateLimited),
    (_http(427), RateLimited),
    (_raw(429), RateLimited),
    (_http(500), WriteError),
    (GarminConnectConnectionError(LEAK), WriteError),
    (requests.exceptions.ConnectionError(LEAK), WriteError),
    (ValueError(LEAK), WriteError),
]


class _Inner:
    def __init__(self, lib: "FakeLib") -> None:
        self.lib = lib

    @property
    def di_token(self) -> str | None:
        return self.lib.di_token

    def _token_expires_soon(self) -> bool:
        return self.lib.refresh_error is not None

    def _refresh_di_token(self) -> None:
        assert self.lib.refresh_error is not None
        raise self.lib.refresh_error

    def dumps(self) -> str:
        return self.lib.tokens

    def loads(self, tokens: str) -> None:
        self.lib.calls.append(("loads", tokens))


class FakeLib:
    """Udaje klasę ``Garmin``: wywołanie = nowa instancja (ta sama, wspólny rejestr)."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.error: Exception | None = None
        self.login_result: tuple[str | None, Any] = (None, None)
        self.reply: Any = {"detailedImportResult": {"successes": [1], "failures": []}}
        self.tokens = "SYNTH-TOKENS"
        self.di_token: str | None = "SYNTH-DI"
        self.refresh_error: Exception | None = None
        self.client = _Inner(self)
        self.password: str | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> "FakeLib":
        self.calls.append(("init", args, kwargs))
        self.password = args[1] if len(args) > 1 else None
        return self

    def _maybe_raise(self) -> None:
        if self.error is not None:
            raise self.error

    def login(self, *args: Any) -> tuple[str | None, Any]:
        self.calls.append(("login", args))
        self._maybe_raise()
        return self.login_result

    def resume_login(self, state: Any, code: str) -> None:
        self.calls.append(("resume", state, code))
        self._maybe_raise()

    def add_body_composition(self, timestamp: str, **fields: Any) -> Any:
        self.calls.append(("add", timestamp, fields))
        self._maybe_raise()
        return self.reply


def test_login_without_mfa_returns_tokens() -> None:
    lib = FakeLib()
    assert GarminWriteClient(lib).login("a@b.test", "pw") == "SYNTH-TOKENS"
    assert lib.calls[0] == ("init", ("a@b.test", "pw"), {"return_on_mfa": True})
    assert ("login", ()) in lib.calls
    assert lib.password is None


def test_login_with_mfa_and_resume_on_same_instance() -> None:
    lib = FakeLib()
    lib.login_result = ("needs_mfa", {"cookie": "SYNTH-STATE"})
    client = GarminWriteClient(lib)
    challenge = client.login("a@b.test", "pw")
    assert isinstance(challenge, MfaChallenge)
    assert "SYNTH-STATE" not in repr(challenge) and lib.password is None
    assert client.resume(challenge, "123456") == "SYNTH-TOKENS"
    assert ("resume", {"cookie": "SYNTH-STATE"}, "123456") in lib.calls
    assert [c[0] for c in lib.calls].count("init") == 1


def test_open_loads_tokens_without_login_and_uploads() -> None:
    lib = FakeLib()
    session = GarminWriteClient(lib).open("SAVED")
    session.upload(WHEN, {"weight": 80.0, "percent_fat": None})
    assert lib.calls == [
        ("init", (), {}),
        ("loads", "SAVED"),
        ("add", WHEN, {"weight": 80.0, "percent_fat": None}),
    ]
    assert session.tokens() == "SYNTH-TOKENS"


@pytest.mark.parametrize(("raised", "expected"), ERRORS)
@pytest.mark.parametrize("operation", ["login", "resume", "upload"])
def test_errors_are_mapped_without_library_text(
    raised: Exception, expected: type[Exception], operation: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    lib = FakeLib()
    client = GarminWriteClient(lib)
    challenge = MfaChallenge(lib, {})
    session = client.open("SAVED")
    lib.error = raised
    with pytest.raises(expected) as info:
        if operation == "login":
            client.login("a@b.test", "pw")
        elif operation == "resume":
            client.resume(challenge, "1")
        else:
            session.upload(WHEN, {"weight": 80.0})
    assert type(info.value) is expected
    assert LEAK not in str(info.value) and LEAK not in caplog.text
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert type(raised).__name__ in str(info.value)


def test_import_failures_are_write_error() -> None:
    lib = FakeLib()
    lib.reply = {"detailedImportResult": {"failures": [{"messages": [LEAK]}]}}
    with pytest.raises(WriteError) as info:
        GarminWriteClient(lib).open("SAVED").upload(WHEN, {"weight": 80.0})
    assert type(info.value) is Rejected
    assert LEAK not in str(info.value)


@pytest.mark.parametrize("raised", [_http(400), _http(409), _http(422), struct.error(LEAK)])
def test_file_errors_reject_only_that_measurement(raised: Exception) -> None:
    lib = FakeLib()
    session = GarminWriteClient(lib).open("SAVED")
    lib.error = raised
    with pytest.raises(Rejected) as info:
        session.upload(WHEN, {"weight": 80.0})
    assert LEAK not in str(info.value)


@pytest.mark.parametrize(
    ("status", "expected"), [(400, AuthFailed), (401, AuthFailed), (429, RateLimited), (503, WriteError)]
)
def test_failed_token_refresh_is_relogin_only_when_token_rejected(
    status: int, expected: type[Exception]
) -> None:
    lib = FakeLib()
    session = GarminWriteClient(lib).open("SAVED")
    lib.refresh_error = GarminConnectAuthenticationError(f"DI token refresh failed: {status}")
    with pytest.raises(expected) as info:
        session.upload(WHEN, {"weight": 80.0})
    assert type(info.value) is expected
    assert not [c for c in lib.calls if c[0] == "add"]


def test_login_without_di_token_is_an_error() -> None:
    lib = FakeLib()
    lib.di_token = None
    with pytest.raises(WriteError):
        GarminWriteClient(lib).login("a@b.test", "pw")


def test_unreadable_tokens_require_new_login() -> None:
    tokens = json.dumps({"di_token": None})
    with pytest.raises(AuthFailed):
        GarminWriteClient(Garmin).open(tokens)


def test_real_library_encodes_all_fields_and_loads_tokens() -> None:
    """Prawdziwa klasa ``Garmin`` z podmienionym POST: bez sieci, sprawdza sygnaturę i kodowanie FIT."""
    sent: list[dict[str, Any]] = []

    def factory(*args: Any, **kwargs: Any) -> Garmin:
        api = Garmin(*args, **kwargs)

        def post(domain: str, path: str, **kw: Any) -> Any:
            sent.append(kw)
            return {"detailedImportResult": {"failures": []}}

        api.client.post = post  # type: ignore[method-assign]
        return api

    tokens = json.dumps({"di_token": "x", "di_refresh_token": "y", "di_client_id": "z"})
    session = GarminWriteClient(factory).open(tokens)
    fields: dict[str, float | None] = {
        "weight": 80.4, "percent_fat": 20.1, "percent_hydration": 55.5, "bone_mass": 3.2,
        "muscle_mass": 60.5, "visceral_fat_rating": 8.0, "basal_met": 1750.0, "bmi": 24.5,
        "metabolic_age": None,
    }  # fmt: skip
    session.upload(datetime.fromtimestamp(1_800_000_000).astimezone().isoformat(), fields)
    assert len(sent) == 1 and "file" in sent[0]["files"]
    assert json.loads(session.tokens()) == json.loads(tokens)


def test_library_logger_is_silenced() -> None:
    assert logging.getLogger("garminconnect.client").getEffectiveLevel() >= logging.CRITICAL
