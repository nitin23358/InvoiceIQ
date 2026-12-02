"""Append-only audit log helper."""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import AuditLog


def audit(db: Session, actor: str, action: str, entity_type: str, entity_id, summary: str,
          before: dict | None = None, after: dict | None = None, reason: str | None = None,
          correlation_id: str | None = None) -> AuditLog:
    row = AuditLog(actor=actor, action=action, entity_type=entity_type, entity_id=None if entity_id is None else str(entity_id),
                   summary=summary, before=before, after=after, reason=reason, correlation_id=correlation_id)
    db.add(row)
    return row
