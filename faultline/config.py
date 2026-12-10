import json
import os
import re
import tempfile
import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class ConfigError(ValueError):
    pass


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    provider: Literal["local", "openai-compatible"] = "local"
    endpoint: str = ""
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
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise ValueError("use a valid Chat Completions URL") from None
        if (
            not parsed.hostname
            or port == 0
            or parsed.username is not None
            or parsed.password is not None
            or any(c.isspace() or ord(c) < 32 for c in value)
            or any(c in value for c in "?#")
            or not parsed.path.endswith("/chat/completions")
        ):
            raise ValueError("use a full Chat Completions URL without credentials, query or fragment")
        if parsed.scheme == "https" or (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            return value
        raise ValueError("use HTTPS for remote endpoints")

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
        if self.auto_cloud and self.provider == "local":
            raise ValueError("automatic cloud consent requires a cloud provider")
        return self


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


def write_private(path: Path, contents: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n"
    )
    temp = Path(file.name)
    try:
        with file:
            file.write(contents)
        temp.replace(path)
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
    if key in {"provider", "endpoint", "model", "api_key_env"} and value != values[key]:
        values["auto_cloud"] = False
    values[key] = value
    updated = validate(values)
    write_private(config_path(), as_toml(updated))
    return updated
