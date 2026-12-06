from decimal import Decimal
from functools import lru_cache
from typing import List, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PLATFORM_COMMISSION_RATE = Decimal("0.05")


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and optional .env files."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "BiteLane"
    app_version: str = "0.1.0"
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: Optional[str] = None

    supabase_url: Optional[str] = None
    supabase_anon_key: Optional[str] = None
    supabase_service_role_key: Optional[str] = None

    razorpay_key_id: Optional[str] = None
    razorpay_key_secret: Optional[str] = None
    razorpay_webhook_secret: Optional[str] = None

    pickup_code_secret: Optional[str] = None
    pickup_code_expiry_hours: int = Field(default=24, ge=1, le=168)
    pickup_code_max_attempts: int = Field(default=5, ge=1, le=20)
    pickup_code_lockout_minutes: int = Field(default=15, ge=1, le=120)
    pickup_verify_rate_limit_max: int = Field(default=20, ge=1, le=200)
    pickup_code_read_rate_limit_max: int = Field(default=30, ge=1, le=300)
    pickup_code_reissue_rate_limit_max: int = Field(default=3, ge=1, le=30)
    pickup_code_reissue_rate_limit_window_seconds: int = Field(
        default=3600, ge=60, le=86400
    )
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=10_485_760)

    order_acceptance_timeout_seconds: int = Field(default=300, ge=30, le=3600)
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.2, le=30.0)
    worker_batch_size: int = Field(default=25, ge=1, le=200)
    worker_lease_seconds: int = Field(default=60, ge=10, le=600)
    refund_retry_max_attempts: int = Field(default=5, ge=1, le=20)
    refund_retry_base_delay_seconds: int = Field(default=5, ge=1, le=300)
    refund_retry_max_delay_seconds: int = Field(default=300, ge=5, le=3600)

    vapid_public_key: Optional[str] = None
    vapid_private_key: Optional[str] = None
    vapid_subject: Optional[str] = None
    push_subscription_encryption_key: Optional[str] = None
    notification_batch_size: int = Field(default=50, ge=1, le=200)
    notification_lease_seconds: int = Field(default=30, ge=5, le=300)
    notification_retry_max_attempts: int = Field(default=6, ge=1, le=20)
    notification_retry_base_delay_seconds: int = Field(default=5, ge=1, le=300)
    notification_retry_max_delay_seconds: int = Field(default=300, ge=5, le=3600)
    push_subscriptions_per_user_limit: int = Field(default=10, ge=1, le=50)
    push_subscribe_rate_limit_max: int = Field(default=20, ge=1, le=200)
    push_unsubscribe_rate_limit_max: int = Field(default=20, ge=1, le=200)
    push_http_timeout_seconds: float = Field(default=10.0, ge=1.0, le=30.0)
    realtime_http_timeout_seconds: float = Field(default=5.0, ge=1.0, le=30.0)

    @property
    def cors_origin_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"prod", "production"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
