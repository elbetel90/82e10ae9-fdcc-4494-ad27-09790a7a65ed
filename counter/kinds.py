"""Delivery kinds named by the Factory contract (CONTRACT.md)."""

from __future__ import annotations

from typing import Any, Mapping, Optional

TICKET_CREATED = "ticket.created"
SCHEDULE_PREFIX = "schedule."
WEBHOOK = "webhook"

APPROVAL_DECIDED = "approval.decided"
REFUND_SETTLED = "refund.settled"

KNOWN_WEBHOOKS = {APPROVAL_DECIDED, REFUND_SETTLED}


def is_known(kind: Any) -> bool:
    if not isinstance(kind, str):
        return False
    return (kind == TICKET_CREATED or kind == WEBHOOK
            or (kind.startswith(SCHEDULE_PREFIX) and len(kind) > len(SCHEDULE_PREFIX)))


def schedule_name(kind: str) -> Optional[str]:
    if isinstance(kind, str) and kind.startswith(SCHEDULE_PREFIX):
        return kind[len(SCHEDULE_PREFIX):] or None
    return None


def webhook_event(payload: Mapping[str, Any]) -> tuple:
    """Return (event type, event data) for a webhook delivery."""
    event = payload.get("type") if isinstance(payload, Mapping) else None
    data = payload.get("data") if isinstance(payload, Mapping) else None
    return (event if isinstance(event, str) else None,
            data if isinstance(data, Mapping) else {})


def ticket_id_from(payload: Mapping[str, Any]) -> Optional[str]:
    if not isinstance(payload, Mapping):
        return None
    value = payload.get("ticket_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    value = payload.get("ticket")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
