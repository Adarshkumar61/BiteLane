from pathlib import Path

import pytest

from app.core.config import Settings, validate_hosting_and_payment_settings


def test_cloudflare_pages_redirects_and_headers_files_present():
    public_dir = Path(__file__).resolve().parents[2] / "frontend" / "public"
    redirects = (public_dir / "_redirects").read_text(encoding="utf-8")
    headers = (public_dir / "_headers").read_text(encoding="utf-8")

    assert "/* /index.html 200" in redirects
    assert "X-Content-Type-Options: nosniff" in headers
    assert "X-Frame-Options: DENY" in headers
    assert "Referrer-Policy: strict-origin-when-cross-origin" in headers
    assert "/sw.js" in headers
    assert "/index.html" in headers


def test_cors_origins_rejects_wildcard_and_trailing_slash():
    with pytest.raises(ValueError, match="wildcard"):
        _ = Settings(_env_file=None, cors_origins="*").cors_origin_list

    with pytest.raises(ValueError, match="exact origin"):
        _ = Settings(
            _env_file=None,
            cors_origins="https://bitelane.pages.dev/",
        ).cors_origin_list

    with pytest.raises(ValueError, match="exact origin"):
        _ = Settings(
            _env_file=None,
            cors_origins="https://bitelane.pages.dev/app",
        ).cors_origin_list

    valid = Settings(
        _env_file=None,
        cors_origins="https://bitelane.pages.dev,http://localhost:5173",
    )
    assert valid.cors_origin_list == [
        "https://bitelane.pages.dev",
        "http://localhost:5173",
    ]


def test_production_requires_non_empty_cors_origins():
    prod_empty = Settings(
        _env_file=None,
        app_env="production",
        cors_origins="",
        razorpay_key_id="rzp_test_123",
    )
    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        validate_hosting_and_payment_settings(prod_empty)


def test_live_payments_false_refuses_live_razorpay_keys():
    settings = Settings(
        _env_file=None,
        live_payments=False,
        razorpay_key_id="rzp_live_abcdef123456",
        razorpay_key_secret="secret",
    )
    assert settings.live_payments is False
    with pytest.raises(RuntimeError, match="LIVE_PAYMENTS"):
        validate_hosting_and_payment_settings(settings)

    test_mode = Settings(
        _env_file=None,
        live_payments=False,
        razorpay_key_id="rzp_test_abcdef123456",
        razorpay_key_secret="secret",
    )
    validate_hosting_and_payment_settings(test_mode)
