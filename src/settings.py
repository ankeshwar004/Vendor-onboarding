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
    database_timeout_seconds: float = Field(default=30, gt=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    test_database_url: SecretStr | None = None
    checkpoint_encryption_key: SecretStr | None = None
    document_storage_backend: Literal["local", "s3"] = "local"
    document_storage_local_dir: Path = Path(".data/documents")
    document_storage_s3_bucket: str = ""
    document_storage_s3_prefix: str = "vendor-guard"
    document_storage_s3_endpoint_url: str = ""
    document_storage_s3_region: str = ""
    document_storage_s3_access_key_id: SecretStr | None = None
    document_storage_s3_secret_access_key: SecretStr | None = None
    reviewer_access_password: SecretStr | None = None

    @model_validator(mode="after")
    def validate_configuration(self) -> Self:
        for name in ("database_url", "app_hmac_secret"):
            if not getattr(self, name).get_secret_value().strip():
                raise ValueError(f"{name.upper()} must be set")
        if self.database_pool_min_size > self.database_pool_max_size:
            raise ValueError("Minimum database pool size exceeds maximum")
        if self.document_storage_backend == "s3" and not self.document_storage_s3_bucket.strip():
            raise ValueError("DOCUMENT_STORAGE_S3_BUCKET must be set for S3 storage")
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
    max_feedback_cycles: int = Field(default=3, ge=1, le=10)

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
    max_attempts: int = Field(default=2, ge=1, le=5)

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_key.get_secret_value().strip() and self.model.strip())


class VisionSettings(BaseSettings):
    """Optional multimodal routing settings; OpenRouter owns the shared credential."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore",
        hide_input_in_errors=True,
    )

    enable_vision_llm: bool = False
    vision_llm_model: str = ""
    ocr_confidence_threshold: float | None = Field(default=None, gt=0, le=1)
    vision_max_pages: int = Field(default=2, ge=1, le=10)
    vision_image_dpi: int = Field(default=200, ge=100, le=300)
    vision_max_image_bytes: int = Field(default=2_000_000, ge=100_000, le=10_000_000)

    @property
    def configured(self) -> bool:
        return self.enable_vision_llm and bool(self.vision_llm_model.strip())
