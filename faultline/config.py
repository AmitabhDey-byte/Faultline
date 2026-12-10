import json
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class ConfigError(ValueError):
    pass


ProviderName = Literal["local", "offline", "gemini", "openai", "grok", "cloudflare", "openai-compatible"]
_PRESETS = {
    "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "GEMINI_API_KEY"),
    "openai": ("OpenAI", "https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
    "grok": ("Grok", "https://api.x.ai/v1/chat/completions", "XAI_API_KEY"),
}
_LOOPBACK = {"127.0.0.1", "::1"}


@dataclass(frozen=True)
class InferenceTarget:
    label: str
    endpoint: str
    key_env: str = ""
    remote: bool = True
    token_parameter: str = "max_tokens"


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
    cloud_url: str = ""
    model: str = ""
    api_key_env: str = ""
    auto_detect: bool = True
    auto_cloud: bool = False
    timeout: float = Field(default=12.0, gt=0, le=120)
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

    @field_validator("cloud_url")
    @classmethod
    def validate_cloud_url(cls, value: str) -> str:
        if not value:
            return value
        parsed = _url(value)
        if parsed.path not in {"", "/"} or not (
            parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in _LOOPBACK)
        ):
            raise ValueError("use the HTTPS origin of the Faultline cloud service")
        port = f":{parsed.port}" if parsed.port not in {None, 80 if parsed.scheme == "http" else 443} else ""
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        return f"{parsed.scheme}://{host}{port}"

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
        if (self.provider in _PRESETS or self.provider == "offline") and not self.model:
            raise ValueError("set model before enabling this provider")
        if self.provider == "offline" and re.search(r"[:-]cloud(?:[:/]|$)", self.model, re.I):
            raise ValueError("choose a locally installed model instead of a cloud model")
        if self.provider == "cloudflare" and not self.cloud_url:
            raise ValueError("set cloud_url before enabling paid Cloudflare")
        if self.auto_cloud and self.provider in {"local", "offline"}:
            raise ValueError("automatic cloud consent requires a cloud provider")
        return self

    @property
    def target(self) -> InferenceTarget | None:
        if self.provider == "local":
            return None
        if self.provider == "offline":
            return InferenceTarget("Offline model", self.offline_endpoint, remote=False)
        if self.provider == "cloudflare":
            return InferenceTarget("Paid Cloudflare", f"{self.cloud_url}/v1/diagnose")
        if self.provider == "openai-compatible":
            return InferenceTarget("Cloud LLM", self.endpoint, self.api_key_env)
        label, endpoint, default_key_env = _PRESETS[self.provider]
        return InferenceTarget(label, endpoint, default_key_env, token_parameter="max_completion_tokens")


def app_dir(variable: str, default: str) -> Path:
    base = Path(os.environ.get(variable, ""))
    return (base if base.is_absolute() else Path.home() / default) / "faultline"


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
        return Settings()
    except (tomllib.TOMLDecodeError, UnicodeError) as error:
        raise ConfigError("invalid TOML in the Faultline configuration") from error
    return validate(values)


def as_toml(settings: Settings) -> str:
    contents = "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
        for key, value in settings.model_dump().items()
    )
    return contents.replace("\x7f", r"\u007f")


def write_private(path: Path, contents: str, *, replace: bool = True) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n"
    )
    temp = Path(file.name)
    try:
        with file:
            file.write(contents)
        if replace:
            temp.replace(path)
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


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
    if key in {"provider", "endpoint", "cloud_url", "model", "api_key_env"} and value != values[key]:
        values["auto_cloud"] = False
    values[key] = value
    updated = validate(values)
    write_private(config_path(), as_toml(updated))
    return updated
