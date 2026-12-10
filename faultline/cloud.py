import hashlib
import re
import secrets
from dataclasses import asdict
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .config import Settings, app_dir, write_private
from .core import Diagnosis, Failure
from .llm import InferenceError, exchange


class Checkout(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    balance: int = Field(ge=0)
    amount_minor: int | None = Field(default=None, ge=1)
    credits: int | None = Field(default=None, ge=1)
    checkout_url: str | None = None

    @field_validator("checkout_url")
    @classmethod
    def validate_link(cls, value: str | None) -> str | None:
        if value is not None:
            url = urlsplit(value)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or any(c.isspace() or ord(c) < 32 for c in value)
                or "\\" in value
            ):
                raise ValueError("invalid checkout link")
        return value


class Cloudflare:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        if not settings.cloud_url:
            raise InferenceError("set cloud_url to your Faultline cloud service first")
        self.origin = settings.cloud_url
        self.timeout = settings.timeout
        self.transport = transport
        fingerprint = hashlib.sha256(self.origin.encode()).hexdigest()
        self.token_file = app_dir("XDG_STATE_HOME", ".local/state") / "cloud" / f"{fingerprint}.token"

    def _token(self, *, create: bool = False) -> str:
        if create:
            try:
                write_private(self.token_file, "flc_" + secrets.token_hex(32) + "\n", replace=False)
            except FileExistsError:
                pass
            except OSError:
                raise InferenceError("could not save a local Cloudflare access token") from None
        try:
            token = self.token_file.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            raise InferenceError("no cloud pass yet. Run faultline cloud buy") from None
        except (OSError, UnicodeError):
            raise InferenceError("could not read the local Cloudflare access token") from None
        if not re.fullmatch(r"flc_[0-9a-f]{64}", token):
            raise InferenceError("the local Cloudflare access token is invalid")
        return token

    def checkout(self, *, buy: bool = False) -> Checkout:
        response = exchange(
            "POST" if buy else "GET", self.origin + ("/v1/checkouts" if buy else "/v1/status"),
            self.timeout, token=self._token(create=buy), transport=self.transport,
        )
        try:
            return Checkout.model_validate_json(response)
        except ValidationError:
            raise InferenceError("the cloud service returned invalid checkout details") from None

    def diagnose(self, context: Failure) -> Diagnosis:
        response = exchange(
            "POST", self.origin + "/v1/diagnose", self.timeout,
            token=self._token(), payload=asdict(context), transport=self.transport,
        )
        try:
            return Diagnosis.model_validate_json(response)
        except ValidationError:
            raise InferenceError("the cloud service returned a malformed diagnosis") from None
