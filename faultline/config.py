import json
import os
import re
import stat
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .backends import HOSTED_ENDPOINT


class ConfigError(ValueError):
    pass


ProviderName = Literal["local", "offline", "hosted", "gemini", "openai", "grok", "openrouter", "openai-compatible"]
_LOOPBACK = {"127.0.0.1", "::1"}


@dataclass(frozen=True)
class InferenceTarget:
    label: str
    endpoint: str
    key_env: str = ""
    remote: bool = True
    token_parameter: str = "max_tokens"
    suggested_model: str = ""
    reasoning_effort: str = ""


API_PROVIDERS = {
    name: InferenceTarget(label, endpoint, key, token_parameter="max_completion_tokens",
                          suggested_model=model, reasoning_effort=effort)
    for name, label, endpoint, key, model, effort in (
        ("gemini", "Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
         "GEMINI_API_KEY", "gemini-3.5-flash-lite", ""),
        ("openai", "OpenAI", "https://api.openai.com/v1/chat/completions",
         "OPENAI_API_KEY", "gpt-6-luna", "low"),
        ("grok", "Grok", "https://api.x.ai/v1/chat/completions", "XAI_API_KEY", "grok-4.3", "none"),
        ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1/chat/completions",
         "OPENROUTER_API_KEY", "openrouter/free", ""),
    )
}


def _url(value: str):
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("use a valid HTTP URL") from None
    if (
        not parsed.hostname
        or port == 0
        or parsed.username is not None
        or parsed.password is not None
        or any(c.isspace() or ord(c) < 32 for c in value)
        or any(c in value for c in "?#\\")
    ):
        raise ValueError("use a URL without credentials, query strings, or fragments")
    return parsed


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    provider: ProviderName = "local"
    endpoint: str = ""
    offline_endpoint: str = "http://127.0.0.1:11434/v1/chat/completions"
    model: str = ""
    api_key_env: str = ""
    auto_detect: bool = True
    auto_cloud: bool = False
    timeout: float = Field(default=30.0, gt=0, le=120)
    history_limit: int = Field(default=50, ge=0, le=10000)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        if not value:
            return value
        parsed = _url(value)
        if not parsed.path.endswith("/chat/completions"):
            raise ValueError("use a full Chat Completions URL")
        if parsed.scheme == "https" or (
            parsed.scheme == "http" and parsed.hostname in {*_LOOPBACK, "localhost"}
        ):
            return value
        raise ValueError("use HTTPS for remote endpoints")

    @field_validator("offline_endpoint")
    @classmethod
    def validate_offline_endpoint(cls, value: str) -> str:
        parsed = _url(value)
        if (
            parsed.hostname not in _LOOPBACK
            or parsed.scheme not in {"http", "https"}
            or not parsed.path.endswith("/chat/completions")
        ):
            raise ValueError("use a Chat Completions URL on 127.0.0.1 or ::1 for offline inference")
        return value

    @field_validator("api_key_env")
    @classmethod
    def validate_key_env(cls, value: str) -> str:
        if value and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            raise ValueError("use an environment variable name")
        return value

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if any(c.isspace() or ord(c) < 32 for c in value):
            raise ValueError("use a model identifier without whitespace")
        return value

    @model_validator(mode="after")
    def validate_provider(self) -> "Settings":
        if self.provider == "openai-compatible" and not (self.endpoint and self.model):
            raise ValueError("set endpoint and model before enabling the cloud provider")
        if (self.provider in API_PROVIDERS or self.provider == "offline") and not self.model:
            raise ValueError("set model before enabling this provider")
        if self.provider == "offline" and re.search(r"[:-]cloud(?:[:/]|$)", self.model, re.I):
            raise ValueError("choose a locally installed model instead of a cloud model")
        if self.auto_cloud and self.provider in {"local", "offline"}:
            raise ValueError("automatic cloud consent requires a cloud provider")
        return self

    @property
    def target(self) -> InferenceTarget | None:
        if self.provider == "local":
            return None
        if self.provider == "offline":
            return InferenceTarget("Offline model", self.offline_endpoint, remote=False)
        if self.provider == "openai-compatible":
            return InferenceTarget("Cloud LLM", self.endpoint, self.api_key_env)
        if self.provider == "hosted":
            return InferenceTarget("Faultline Hosted", HOSTED_ENDPOINT, suggested_model="faultline")
        return API_PROVIDERS[self.provider]

    @property
    def effective_model(self) -> str:
        return "faultline" if self.provider == "hosted" else self.model


def app_dir(variable: str, default: str) -> Path:
    base = Path(os.environ.get(variable, ""))
    if base.is_absolute():
        return base / "faultline"
    if os.name == "nt":
        roaming = variable == "XDG_CONFIG_HOME"
        base = Path(os.environ.get("APPDATA" if roaming else "LOCALAPPDATA", ""))
        if not base.is_absolute():
            base = Path.home() / "AppData" / ("Roaming" if roaming else "Local")
        return base / "Faultline"
    return Path.home() / default / "faultline"


def config_path() -> Path:
    return app_dir("XDG_CONFIG_HOME", ".config") / "config.toml"


def validate(values: dict) -> Settings:
    try:
        return Settings.model_validate(values)
    except ValidationError as error:
        details = [
            f"{next((key for key in item['loc'] if key in Settings.model_fields), 'config')}: {item['msg']}"
            for item in error.errors(include_input=False, include_context=False, include_url=False)
        ]
        raise ConfigError("; ".join(details)) from None


def load_settings() -> Settings:
    try:
        with config_path().open("rb") as file:
            values = tomllib.load(file)
    except FileNotFoundError:
        for provider in ("openrouter", "openai", "gemini", "grok"):
            target = API_PROVIDERS[provider]
            if os.environ.get(target.key_env):
                return Settings(provider=provider, model=target.suggested_model)
        return Settings(provider="hosted")
    except (tomllib.TOMLDecodeError, UnicodeError) as error:
        raise ConfigError("invalid TOML in the Faultline configuration") from error
    values.pop("cloud_url", None)
    if values.get("provider") == "cloudflare":
        values.update(provider="local", auto_cloud=False)
    return validate(values)


def as_toml(settings: Settings) -> str:
    contents = "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
        for key, value in settings.model_dump().items()
    )
    return contents.replace("\x7f", r"\u007f")


def write_private(path: Path, contents: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n"
    )
    temp = Path(file.name)
    try:
        with file:
            file.write(contents)
        for attempt in range(4):
            try:
                temp.replace(path)
                break
            except PermissionError as error:
                if os.name != "nt" or getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 3:
                    raise
                time.sleep(0.025 * (attempt + 1))
    finally:
        temp.unlink(missing_ok=True)


def saved_api_key(provider: str) -> str:
    if not sys.platform.startswith("linux") or provider not in API_PROVIDERS:
        return ""
    path = config_path().with_name(f"{provider}.key")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "r", encoding="utf-8") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return ""
            return file.read(4097).strip() if info.st_size <= 4096 else ""
    except (OSError, UnicodeError):
        return ""


def set_setting(settings: Settings, key: str, raw: str) -> Settings:
    values = settings.model_dump()
    if key not in values:
        raise ConfigError("unknown setting. Run faultline config to list the available keys.")
    value: str | bool | float | int = raw
    try:
        if isinstance(values[key], bool):
            value = {"true": True, "false": False}[raw]
        elif isinstance(values[key], int):
            value = int(raw)
        elif isinstance(values[key], float):
            value = float(raw)
    except (ValueError, KeyError):
        raise ConfigError(f"{key} expects a {type(values[key]).__name__} value") from None
    if key in {"provider", "endpoint", "model", "api_key_env"} and value != values[key]:
        values["auto_cloud"] = False
    if key == "provider" and raw in API_PROVIDERS and not values["model"]:
        values["model"] = API_PROVIDERS[raw].suggested_model
    values[key] = value
    updated = validate(values)
    write_private(config_path(), as_toml(updated))
    return updated


def configure_api(settings: Settings, provider: str, model: str, key: str = "") -> Settings:
    if provider not in API_PROVIDERS:
        raise ConfigError("choose Gemini, OpenAI, Grok, or OpenRouter")
    updated = validate({**settings.model_dump(), "provider": provider, "model": model, "auto_cloud": False})
    if key and sys.platform.startswith("linux"):
        if len(key) > 4096:
            raise ConfigError("API key exceeds 4096 characters")
        write_private(config_path().with_name(f"{provider}.key"), key)
    write_private(config_path(), as_toml(updated))
    return updated
