"""Approval-result matching.

Write tools were never sampled.  An approval request may return its id under any
key at any depth, so every id-like value in the whole result is kept.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

ID_KEYS = ("id", "ref", "approval_id", "request_id", "reference", "approval_ref")


def _walk(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            if isinstance(child, (Mapping, list, tuple)):
                yield from _walk(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _walk(child)


def collect_ids(result: Any) -> List[str]:
    ids: List[str] = []
    if isinstance(result, str) and result.strip():
        return [result.strip()]
    for mapping in _walk(result):
        for key, value in mapping.items():
            if not isinstance(value, (str, int)):
                continue
            key_text = str(key)
            if (key_text in ID_KEYS or "id" in key_text.lower()
                    or "ref" in key_text.lower()):
                text = str(value).strip()
                if text and text not in ids:
                    ids.append(text)
    return ids


def approval_id(result: Any) -> Optional[str]:
    ids = collect_ids(result)
    return ids[0] if ids else None


def matches(result_ids: Iterable[str], approval_id_value: Optional[str],
            subject: Optional[str], summary: Optional[str],
            ticket_id: Optional[str]) -> bool:
    kept = {str(value) for value in result_ids if value}
    if approval_id_value and str(approval_id_value) in kept:
        return True
    if not ticket_id:
        return False
    ticket = str(ticket_id)
    return ticket in (subject or "") or ticket in (summary or "")


def approval_summary(ticket_id: str, amount_minor: int, reason: str) -> str:
    return ("Ticket %s: approval requested for %d minor units. %s"
            % (ticket_id, amount_minor, reason))


def read_decision(payload: Mapping[str, Any]) -> Dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    return {
        "approval_id": data.get("approval_id"),
        "subject": data.get("subject"),
        "amount": data.get("amount"),
        "decision": data.get("decision"),
        "by": data.get("by"),
    }
