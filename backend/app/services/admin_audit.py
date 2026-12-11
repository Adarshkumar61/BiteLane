from typing import Any, Literal, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.models import AdminAuditLog

AdminAuditTargetType = Literal["restaurant", "order", "refund"]


def record_admin_audit_event(
    db: Session,
    *,
    actor_id: UUID,
    action_type: str,
    target_type: AdminAuditTargetType,
    target_id: UUID,
    target_label: Optional[str] = None,
    previous_state: Optional[str] = None,
    new_state: Optional[str] = None,
    reason: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
) -> AdminAuditLog:
    """Append an immutable admin audit record inside the caller's active transaction."""
    cleaned_reason = reason.strip()[:500] if reason and reason.strip() else None
    cleaned_label = target_label.strip()[:200] if target_label and target_label.strip() else None
    entry = AdminAuditLog(
        actor_id=actor_id,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        target_label=cleaned_label,
        previous_state=previous_state,
        new_state=new_state,
        reason=cleaned_reason,
        details=details,
    )
    db.add(entry)
    return entry
