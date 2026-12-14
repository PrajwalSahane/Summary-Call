"""Validated application configuration: process environment > root .env > config.toml.

This module is the only backend .env loader. It does not contact any provider or
database. Config validation errors identify keys without echoing their values.
"""
from functools import lru_cache
import os
from pathlib import Path
import tomllib
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env', override=False)


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, hide_input_in_errors=True)

    APP_ENV: Literal['development', 'test', 'production'] | None = None
    RENDER: bool = False
    APP_SECRET_KEY: str = Field(default='', repr=False)
    APP_PUBLIC_URL: str = 'http://localhost:5173'
    SMTP_HOST: str = ''
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USERNAME: str = ''
    SMTP_PASSWORD: str = Field(default='', repr=False)
    SMTP_FROM: str = ''
    SMTP_IMPLICIT_TLS: bool = False
    OPERATIONS_EMAIL: str = ''
    APP_INSTANCES: int = Field(default=1, ge=1, le=1)
    GOOGLE_CLIENT_ID: str = ''
    GOOGLE_API_KEY: str = Field(default='', repr=False)
    GEMINI_MODEL: str = ''
    OPENROUTER_API_KEY: str = Field(default='', repr=False)
    OPENROUTER_MODEL: str = ''
    MISTRAL_API_KEY: str = Field(default='', repr=False)
    RAZORPAY_KEY_ID: str = ''
    RAZORPAY_KEY_SECRET: str = Field(default='', repr=False)
    RAZORPAY_WEBHOOK_SECRET: str = Field(default='', repr=False)
    RAZORPAY_PLAN_ID_PLUS: str = ''
    RAZORPAY_PLAN_ID_PRO: str = ''
    RAZORPAY_PLAN_ID_MAX: str = ''
    DATABASE_URL: str = Field(default='', repr=False)
    DATABASE_HOST: str = ''
    DATABASE_PORT: int = Field(default=5432, ge=1, le=65535)
    DATABASE_USER: str = ''
    DATABASE_PASSWORD: str | None = Field(default=None, repr=False)
    DATABASE_NAME: str = 'postgres'
    DATABASE_SSL: bool = True
    DOCS_DIR: str = str(ROOT / 'Docs')
    CORS_ALLOW_ORIGINS: str = 'http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173'
    BILLING_TEST_FIRM_NAME: str = ''
    BILLING_TEST_UNTIL: str = ''
    PORT: int = Field(default=8000, ge=1, le=65535)

    ACCESS_TOKEN_TTL_SECONDS: int = Field(gt=0)
    REFRESH_TOKEN_TTL_SECONDS: int = Field(gt=0)
    DB_POOL_MIN: int = Field(ge=0)
    DB_POOL_MAX: int = Field(ge=1)
    DB_COMMAND_TIMEOUT: int = Field(gt=0)
    DB_MAX_INACTIVE_CONN_LIFETIME: int = Field(ge=0)
    DB_DISABLE_STATEMENT_CACHE: bool
    PDF_TEXT_EXTRACTION: Literal['auto', 'library', 'mistral']
    PDF_AUTO_AVG_CHARS_THRESHOLD: int = Field(ge=0)
    BANK_EXTRACTION_STRATEGY: Literal['library_first', 'ai_only', 'recipe_first', 'config_first']
    BANK_FULL_AI_ENABLED: bool
    BANK_LOCAL_OCR_ENABLED: bool
    BANK_LOCAL_TIMEOUT_SECONDS: int = Field(ge=1, le=600)
    BANK_LOCAL_SLM_ENABLED: bool
    BANK_LAYOUT_GUIDANCE_ENABLED: bool
    BANK_LOCAL_SLM_URL: str = 'http://127.0.0.1:18081'
    DOCUMENT_STORAGE_HEADROOM_BYTES: int = Field(ge=0)
    EXTRACTION_DIAGNOSTICS_ENABLED: bool
    EXTRACTION_DIAGNOSTICS_RETENTION_DAYS: int = Field(ge=1, le=3650)
    EXTRACTION_DIAGNOSTICS_MAX_DOCUMENT_BYTES: int = Field(gt=0)
    EXTRACTION_DIAGNOSTICS_MAX_ROOT_BYTES: int = Field(gt=0)
    EXTRACTION_DIAGNOSTICS_MAX_PNG_SIDE: int = Field(ge=100, le=2000)
    EXTRACTION_DIAGNOSTICS_RENDER_BUDGET_SECONDS: int = Field(gt=0, le=3600)
    GEMINI_BATCH_SIZE: int = Field(ge=1, le=16)
    GEMINI_BATCH_CONCURRENCY: int = Field(ge=1, le=32)
    GEMINI_REQUEST_TIMEOUT_SECONDS: int = Field(ge=30, le=300)
    GEMINI_ORDERED_BATCHES: bool
    BANK_AI_PROVIDER: Literal['gemini', 'openrouter']
    OPENROUTER_REQUEST_TIMEOUT_SECONDS: int = Field(ge=30, le=600)
    BILLING_CHECKOUT_ENABLED: bool
    BILLING_PROCESSING_ENABLED: bool
    BILLING_FREE_CONCURRENCY: int = Field(gt=0)
    BILLING_FREE_ATTEMPTS: int = Field(gt=0)
    BILLING_FREE_PAGES: int = Field(gt=0)
    BILLING_FREE_STORAGE_BYTES: int = Field(gt=0)
    BILLING_PAID_CONCURRENCY: int = Field(gt=0)
    BILLING_PAID_ATTEMPTS: int = Field(gt=0)
    BILLING_PAID_PAGES: int = Field(gt=0)
    BILLING_PAID_STORAGE_BYTES: int = Field(gt=0)

    @field_validator('PDF_TEXT_EXTRACTION', mode='before')
    @classmethod
    def extraction_alias(cls, value):
        value = str(value).strip().lower()
        return {'odl': 'library', 'opendataloader': 'library', 'ocr': 'mistral', 'api': 'mistral',
                'default': 'auto', 'smart': 'auto', 'detect': 'auto', 'mixed': 'auto'}.get(value, value)

    @model_validator(mode='after')
    def pool_bounds(self):
        if self.DB_POOL_MIN > self.DB_POOL_MAX:
            raise ValueError('DB_POOL_MIN must not exceed DB_POOL_MAX')
        if self.BANK_LOCAL_SLM_ENABLED:
            if self.BANK_LAYOUT_GUIDANCE_ENABLED:
                raise ValueError('Select only one bank guidance provider')
            from accounting.local_slm import validate_endpoint
            validate_endpoint(self.BANK_LOCAL_SLM_URL)
            if self.production:
                raise ValueError('BANK_LOCAL_SLM_ENABLED is restricted to local evaluation')
        return self

    @property
    def production(self):
        return self.APP_ENV == 'production' or self.RENDER

    @property
    def cors_origins(self):
        origins = [origin.strip().rstrip('/') for origin in self.CORS_ALLOW_ORIGINS.split(',') if origin.strip()]
        if self.production and '*' in origins:
            raise ValueError('Production CORS_ALLOW_ORIGINS must list explicit origins')
        return origins


# Only required fields are versioned defaults; optional fields describe a deployment.
CONFIG_KEYS = frozenset(name for name, field in Settings.model_fields.items() if field.is_required())
CONFIG_SECTIONS = frozenset(('security', 'database', 'extraction', 'billing', 'processing_free', 'processing_paid'))


@lru_cache(maxsize=1)
def _defaults():
    with (ROOT / 'config.toml').open('rb') as source:
        groups = tomllib.load(source)
    values = {}
    for group, entries in groups.items():
        if group not in CONFIG_SECTIONS or not isinstance(entries, dict):
            raise RuntimeError(f'Unknown configuration section: {group}')
        for key, value in entries.items():
            if key not in CONFIG_KEYS or key in values:
                raise RuntimeError(f'Unknown, duplicate or environment-only configuration key: {key}')
            values[key] = value
    return values


def validate_settings(defaults, environment):
    values = {**defaults, **{key: value for key, value in environment.items() if key in Settings.model_fields}}
    try:
        return Settings.model_validate(values)
    except ValidationError as exc:
        # Do not expose input values, including malformed credentials, in logs.
        fields = ', '.join('.'.join(map(str, error['loc'])) or 'DB_POOL_MIN/DB_POOL_MAX'
                           for error in exc.errors(include_input=False))
        raise RuntimeError(f'Invalid application settings: {fields}') from None


@lru_cache(maxsize=1)
def _configured(environment):
    return validate_settings(_defaults(), dict(environment))


def get_settings():
    # Observe explicit environment changes in tests/CLI tools without reparsing
    # the model on every request. Blank optional overrides use their defaults.
    environment = tuple((key, os.environ[key]) for key in Settings.model_fields
                        if key in os.environ and (os.environ[key] != '' or key == 'DATABASE_PASSWORD'))
    return _configured(environment)
