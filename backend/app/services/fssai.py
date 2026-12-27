"""Explicit FSSAI verification modes, allowed status transitions, and public badge rules."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from fastapi import HTTPException, status


class FssaiMode(str, Enum):
    FSSAI_NUMBER = "fssai_number"
    STREET_VENDING_CERT = "street_vending_cert"
    HELP_APPLY = "help_apply"


class FssaiStatus(str, Enum):
    NOT_STARTED = "not_started"
    PENDING_VERIFICATION = "pending_verification"
    HELP_REQUESTED = "help_requested"
    HELP_IN_PROGRESS = "help_in_progress"
    VERIFIED = "verified"
    REJECTED = "rejected"


ALLOWED_FSSAI_TRANSITIONS: dict[str, frozenset[str]] = {
    FssaiStatus.NOT_STARTED.value: frozenset(
        {FssaiStatus.PENDING_VERIFICATION.value, FssaiStatus.HELP_REQUESTED.value}
    ),
    FssaiStatus.HELP_REQUESTED.value: frozenset(
        {FssaiStatus.HELP_IN_PROGRESS.value, FssaiStatus.PENDING_VERIFICATION.value}
    ),
    FssaiStatus.HELP_IN_PROGRESS.value: frozenset(
        {FssaiStatus.PENDING_VERIFICATION.value}
    ),
    FssaiStatus.PENDING_VERIFICATION.value: frozenset(
        {FssaiStatus.VERIFIED.value, FssaiStatus.REJECTED.value}
    ),
    FssaiStatus.REJECTED.value: frozenset(
        {FssaiStatus.PENDING_VERIFICATION.value, FssaiStatus.HELP_REQUESTED.value}
    ),
    FssaiStatus.VERIFIED.value: frozenset(
        {
            FssaiStatus.PENDING_VERIFICATION.value,
            FssaiStatus.HELP_REQUESTED.value,
            FssaiStatus.NOT_STARTED.value,
        }
    ),
}


def validate_fssai_transition(current_status: str, target_status: str) -> None:
    if current_status == target_status:
        return
    allowed = ALLOWED_FSSAI_TRANSITIONS.get(current_status, frozenset())
    if target_status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Invalid FSSAI status transition from '{current_status}' to '{target_status}'.",
        )


def public_fssai_display(
    *,
    fssai_mode: Optional[str],
    fssai_status: str,
    fssai_number: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Return (public_fssai_number, public_fssai_label) without exposing docs or personal info."""
    if fssai_status != FssaiStatus.VERIFIED.value:
        return None, None
    if fssai_mode == FssaiMode.FSSAI_NUMBER.value and fssai_number:
        return fssai_number, f"FSSAI {fssai_number}"
    if fssai_mode == FssaiMode.STREET_VENDING_CERT.value:
        return None, "Verified street vendor"
    return None, None


def apply_fssai_update(
    restaurant,
    *,
    fssai_mode: Optional[str] = None,
    fssai_number: Optional[str] = None,
    fssai_holder_name: Optional[str] = None,
    force_reset: bool = False,
) -> None:
    """Apply FSSAI field updates and transition/reset verification status consistently."""
    changed = force_reset or (
        (fssai_mode is not None and fssai_mode != restaurant.fssai_mode)
        or (fssai_number is not None and fssai_number != restaurant.fssai_number)
        or (
            fssai_holder_name is not None
            and fssai_holder_name != restaurant.fssai_holder_name
        )
    )
    if fssai_mode is not None:
        restaurant.fssai_mode = fssai_mode
    if fssai_number is not None:
        restaurant.fssai_number = fssai_number
    if fssai_holder_name is not None:
        restaurant.fssai_holder_name = fssai_holder_name

    if not changed and restaurant.fssai_status == FssaiStatus.VERIFIED.value:
        return

    if restaurant.fssai_mode == FssaiMode.HELP_APPLY.value:
        if changed or restaurant.fssai_status in {
            FssaiStatus.NOT_STARTED.value,
            FssaiStatus.REJECTED.value,
            FssaiStatus.VERIFIED.value,
        }:
            validate_fssai_transition(
                restaurant.fssai_status,
                FssaiStatus.HELP_REQUESTED.value,
            )
            restaurant.fssai_status = FssaiStatus.HELP_REQUESTED.value
            restaurant.fssai_verified_at = None
            restaurant.fssai_verified_by = None
        return

    if restaurant.fssai_mode in {
        FssaiMode.FSSAI_NUMBER.value,
        FssaiMode.STREET_VENDING_CERT.value,
    } and (changed or fssai_mode is not None):
        is_complete = bool(restaurant.fssai_doc_path) and (
            restaurant.fssai_mode != FssaiMode.FSSAI_NUMBER.value
            or bool(restaurant.fssai_number)
        )
        target_status = (
            FssaiStatus.PENDING_VERIFICATION.value
            if is_complete
            else FssaiStatus.NOT_STARTED.value
        )
        validate_fssai_transition(restaurant.fssai_status, target_status)
        restaurant.fssai_status = target_status
        restaurant.fssai_verified_at = None
        restaurant.fssai_verified_by = None
