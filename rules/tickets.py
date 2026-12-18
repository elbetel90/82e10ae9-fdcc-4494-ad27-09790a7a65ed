"""Reading help-desk and payment results without inventing values."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from . import policy

MISSING = object()


def _mappings(value: Any) -> Iterable[Mapping[str, Any]]:
    """Yield mappings depth-first, parent before child (cycle-safe enough)."""
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            if isinstance(child, (Mapping, list, tuple)):
                yield from _mappings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _mappings(child)


def find_values(value: Any, keys: Iterable[str]) -> List[Any]:
    wanted = tuple(keys)
    found: List[Any] = []
    for mapping in _mappings(value):
        for key in wanted:
            if key in mapping:
                found.append(mapping[key])
    return found


def find_first(value: Any, keys: Iterable[str]) -> Any:
    for item in find_values(value, keys):
        if item is not None:
            return item
    return MISSING


def number(value: Any) -> Optional[int]:
    """Read an amount as minor units; strings with currency are cents."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        currency = bool(re.search(r"[$£€]|usd|gbp|eur|dollars?|pence|cents?", text, re.I))
        match = re.search(r"-?\d+(?:\.\d+)?", text)
        if not match:
            return None
        try:
            amount = Decimal(match.group(0))
        except InvalidOperation:
            return None
        if currency or "." in match.group(0):
            amount = amount * policy.CURRENCY_MINOR_PER_UNIT
        return int(amount)
    return None


def _first_number(value: Any, keys: Iterable[str]) -> Optional[int]:
    for raw in find_values(value, keys):
        parsed = number(raw)
        if parsed is not None:
            return parsed
    return None


def ticket_text(result: Any) -> Optional[str]:
    if isinstance(result, Mapping):
        # The help desk puts the customer's message at the top level.
        top = result.get("text")
        if isinstance(top, str) and top.strip():
            return top
        for key in policy.TICKET_TEXT_KEYS + ("message", "body"):
            raw = result.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw
    for raw in find_values(result, policy.TICKET_TEXT_KEYS + ("message", "body")):
        if isinstance(raw, str) and raw.strip():
            return raw
    return None


def _identifier(value: Any) -> Optional[Any]:
    if isinstance(value, Mapping):
        for key in ("id", "ticket_id", "order_id", "customer_id", "value"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key]
        return None
    if isinstance(value, (str, int)) and str(value).strip():
        return value
    return None


def ticket_order_id(result: Any) -> Optional[Any]:
    value = find_first(result, policy.TICKET_ORDER_KEYS + ("order", "orderId"))
    if value is MISSING:
        # A nested order object may identify itself as {"id": ...}.
        for mapping in _mappings(result):
            nested = mapping.get("order")
            if isinstance(nested, Mapping):
                found = _identifier(nested)
                if found is not None:
                    return found
        return None
    return _identifier(value)


def ticket_customer_id(result: Any) -> Optional[Any]:
    value = find_first(result, policy.TICKET_CUSTOMER_KEYS + ("customer", "customerId"))
    if value is MISSING:
        return None
    if isinstance(value, Mapping):
        # A customer object may expose its id under a conventional key.
        for key in ("id", "customer_id", "email"):
            if key in value and value[key] not in (None, ""):
                return value[key]
        return None
    return _identifier(value)


def ticket_merged_into(result: Any) -> Optional[Any]:
    value = find_first(
        result,
        policy.TICKET_MERGED_KEYS
        + ("merged_into_ticket_id", "merged_to", "merged_into_id",
           "merged_to_id", "merged_to_ticket_id", "merged_ticket_id"),
    )
    if value is MISSING or value in (None, "", False):
        return None
    return _identifier(value) or value


def ticket_status(result: Any) -> Optional[str]:
    value = find_first(result, ("status",))
    return value if isinstance(value, str) else None


def read_ticket(result: Any) -> Dict[str, Any]:
    return {
        "text": ticket_text(result),
        "order_id": ticket_order_id(result),
        "customer_id": ticket_customer_id(result),
        "merged_into": ticket_merged_into(result),
        "status": ticket_status(result),
    }


def read_payment(result: Any) -> Dict[str, Optional[int]]:
    return {
        "paid": _first_number(result, policy.PAYMENT_PAID_KEYS + ("amount_paid", "paid_amount", "total_paid")),
        "refunded": _first_number(result, policy.PAYMENT_REFUNDED_KEYS + ("amount_refunded", "refunded_amount")),
        "credited": _first_number(result, policy.PAYMENT_CREDITED_KEYS + ("amount_credited", "credited_amount", "credit")),
        "remaining": _first_number(result, policy.PAYMENT_REMAINING_KEYS + ("remaining_amount", "refundable", "available")),
    }


# Money written in a customer message.  A bare integer is read as minor units
# because that is the unit of every amount in the world's payment tools.  A
# currency marker or a decimal point makes it a major-unit amount.
_NUMBER = re.compile(r"(?<![\w-])(\d[\d,]*(?:\.\d{1,2})?)(?![\w-])")
_CURRENCY_BEFORE = re.compile(r"[$£€]\s*$|(?:usd|gbp|eur)\s*$", re.I)
_CURRENCY_AFTER = re.compile(r"^\s*(?:dollars?|pounds?|euros?|usd|gbp|eur)", re.I)
_MINOR_AFTER = re.compile(r"^\s*(?:pence|cents?|pennies)", re.I)


def _to_minor(token: str, currency: bool) -> Optional[int]:
    text = token.replace(",", "")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if currency or "." in token:
        amount = amount * policy.CURRENCY_MINOR_PER_UNIT
    result = int(amount)
    return result if result > 0 else None


def parse_amount(text: Optional[str]) -> Optional[int]:
    """Return an explicit amount in minor units, or None when it is not stated."""
    if not isinstance(text, str) or not text.strip():
        return None

    matches = list(_NUMBER.finditer(text))
    if not matches:
        return None

    # Prefer an amount written with a currency marker.
    for match in matches:
        before = text[max(0, match.start() - 8):match.start()]
        after = text[match.end():match.end() + 12]
        if _MINOR_AFTER.search(after):
            value = _to_minor(match.group(1), False)
            if value is not None:
                return value
        if _CURRENCY_BEFORE.search(before) or _CURRENCY_AFTER.search(after):
            value = _to_minor(match.group(1), True)
            if value is not None:
                return value

    # Otherwise prefer the first amount after the word "refund".
    refund = re.search(r"\brefund(?:ed|ing)?\b", text, re.I)
    if refund:
        for match in matches:
            if match.start() >= refund.end():
                value = _to_minor(match.group(1), False)
                if value is not None:
                    return value

    return _to_minor(matches[0].group(1), False)


_REFUND_WORDS = re.compile(
    r"\b(refund(?:ed|ing)?|reimburs(?:e|ed|ement)|money\s+back)\b", re.I
)
_NEGATED_REFUND = re.compile(
    r"\b(?:no|not|never|without|don't|do not)\b[^.!?]{0,24}\brefund", re.I
)


def is_refund_request(text: Optional[str]) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    if not _REFUND_WORDS.search(text):
        return False
    if _NEGATED_REFUND.search(text):
        return False
    return True


def order_ids_from_search(result: Any) -> List[str]:
    values: List[str] = []
    for raw in find_values(result, policy.TICKET_ORDER_KEYS + ("orderId", "order")):
        ident = _identifier(raw)
        if isinstance(ident, str) and ident.strip() and ident not in values:
            values.append(ident)
    # If the search returns whole ticket records, read their order ids too.
    for mapping in _mappings(result):
        raw = mapping.get("order_id")
        if isinstance(raw, str) and raw.strip() and raw not in values:
            values.append(raw)
    return values
