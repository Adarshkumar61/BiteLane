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
        {FssaiStatus.PENDING_VERIFICATION.value}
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
