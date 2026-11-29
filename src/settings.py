from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr
    app_hmac_secret: SecretStr
    database_pool_min_size: int = Field(default=1, ge=1)
    database_pool_max_size: int = Field(default=4, ge=1)
    database_timeout_seconds: float = Field(default=10, gt=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    test_database_url: SecretStr | None = None

    @model_validator(mode="after")
    def validate_configuration(self) -> Self:
        for name in ("database_url", "app_hmac_secret"):
            if not getattr(self, name).get_secret_value().strip():
                raise ValueError(f"{name.upper()} must be set")
        if self.database_pool_min_size > self.database_pool_max_size:
            raise ValueError("Minimum database pool size exceeds maximum")
        return self


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = Field(min_length=1)
    name_match_threshold: float = Field(gt=0, le=100)
    extraction_confidence_threshold: float = Field(gt=0, le=1)
    ocr_confidence_threshold: float = Field(gt=0, le=1)
    ocr_dpi: int = Field(ge=100, le=300)
    account_min_digits: int = Field(ge=1)
    account_max_digits: int = Field(ge=1)
    max_pdf_bytes: int = Field(ge=1)
    max_pdf_pages: int = Field(default=20, ge=1, le=100)
    max_pdf_text_chars: int = Field(default=20000, ge=1, le=100000)

    @model_validator(mode="after")
    def validate_account_bounds(self) -> Self:
        if self.account_min_digits > self.account_max_digits:
            raise ValueError("Minimum account length exceeds maximum")
        return self


def load_policy(path: Path = Path("config/policy.yml")) -> Policy:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Policy(**data)


class OpenRouterSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore",
        hide_input_in_errors=True, env_prefix="OPENROUTER_",
    )

    api_key: SecretStr | None = None
    model: str = ""
    timeout_seconds: float = Field(default=20, gt=0, le=60)

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_key.get_secret_value().strip() and self.model.strip())
