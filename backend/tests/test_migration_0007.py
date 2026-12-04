from pathlib import Path


def test_phone_auth_migration_preserves_profiles_and_requires_auth_verification() -> None:
    migration_path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "0007_verified_phone_auth.py"
    )
    migration_source = migration_path.read_text(encoding="utf-8")

    assert 'down_revision: Union[str, Sequence[str], None] = "0006_refund_lifecycle"' in migration_source
    assert 'sa.Column("email", sa.String(length=320), nullable=True)' in migration_source
    assert 'sa.Column("verified_phone", sa.String(length=32), nullable=True)' in migration_source
    assert 'sa.Column("phone_verified_at", sa.DateTime(timezone=True), nullable=True)' in migration_source
    assert "NEW.phone_confirmed_at IS NOT NULL" in migration_source
    assert "length(digits) BETWEEN 8 AND 15" in migration_source
    assert "AFTER UPDATE OF phone, phone_confirmed_at ON auth.users" in migration_source
    assert "public.phone_number_key(existing_profile.verified_phone)" in migration_source
    assert "public.phone_number_key(existing_profile.phone)" in migration_source
    assert "existing_profile.id <> NEW.id" in migration_source
    assert "ON CONFLICT (id) DO NOTHING" in migration_source
    assert "raw_user_meta_data ->> 'phone_verified'" not in migration_source
    assert "DROP TABLE" not in migration_source
