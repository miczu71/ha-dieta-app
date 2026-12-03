"""Fałszywy klient zapisu do Garmina (``WriteClient``): bez sieci. Dane syntetyczne."""

from collections.abc import Callable, Mapping

from dieta.garmin_write_client import MfaChallenge
from dieta.store import BodyRow

EMAIL = "synth@example.test"
PW = "SYNTH-GARMIN-PASSWORD"
TOKENS = "SYNTH-GARMIN-TOKENS-0"
MFA_STATE = "SYNTH-GARMIN-MFA-STATE"
SECRETS = (EMAIL, PW, "SYNTH-GARMIN-TOKENS", MFA_STATE)
NOW = 1_800_000_000
DAY = 86_400


def body(ts: int, source: str = "zepp", weight: float | None = 80.0) -> BodyRow:
    return BodyRow(
        ts,
        source,
        weight_kg=weight,
        fat_pct=20.0,
        muscle_pct=60.5,
        water_pct=55.0,
        bone_kg=3.2,
        visceral=8.0,
        bmr_kcal=1750.0,
        bmi=24.5,
        metabolic_age=33.0,
        impedance=500.0,
    )


class Clock:
    def __init__(self) -> None:
        self.t = float(NOW)

    def __call__(self) -> float:
        return self.t


class FakeSession:
    def __init__(self, client: "FakeWriteClient", tokens: str) -> None:
        self.client = client
        self.current = tokens

    def upload(self, when: str, fields: Mapping[str, float | None]) -> None:
        self.client.on_upload()
        if self.client.rotate:
            self.client.rotations += 1
            self.current = f"SYNTH-GARMIN-TOKENS-{self.client.rotations}"
        if self.client.upload_errors:
            error = self.client.upload_errors.pop(0)
            if error is not None:
                raise error
        self.client.uploads.append((when, dict(fields)))

    def tokens(self) -> str:
        return self.current


class FakeWriteClient:
    def __init__(self) -> None:
        self.mfa = False
        self.rotate = True
        self.rotations = 0
        self.logins: list[tuple[str, str]] = []
        self.codes: list[str] = []
        self.opened: list[str] = []
        self.uploads: list[tuple[str, dict[str, float | None]]] = []
        self.login_errors: list[Exception] = []
        self.resume_errors: list[Exception] = []
        self.upload_errors: list[Exception | None] = []  # kolejka na wysyłki; None = udana
        self.on_upload: Callable[[], None] = lambda: None
        self.on_login: Callable[[], None] = lambda: None

    def login(self, email: str, password: str) -> str | MfaChallenge:
        self.logins.append((email, password))
        self.on_login()
        if self.login_errors:
            raise self.login_errors.pop(0)
        return MfaChallenge(object(), MFA_STATE) if self.mfa else TOKENS

    def resume(self, challenge: MfaChallenge, code: str) -> str:
        assert challenge.state == MFA_STATE
        self.codes.append(code)
        if self.resume_errors:
            raise self.resume_errors.pop(0)
        return TOKENS

    def open(self, tokens_json: str) -> FakeSession:
        self.opened.append(tokens_json)
        return FakeSession(self, tokens_json)
