"""The client's refund decision: what the ticket asks for, up to what was paid."""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import policy
from .tickets import parse_amount, read_payment, read_ticket


def _handoff(reason: str, why: str, ticket: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    decision = {
        "action": "handoff",
        "reason": reason,
        "why": why,
        "rules": [],
        "ticket": ticket,
    }
    if extra:
        decision.update(extra)
    return decision


def decide(ticket_result: Any, payment_result: Any = None) -> Dict[str, Any]:
    """Decide one ticket from the client's stated rules.

    Missing information is unknown.  The safe course is to hand the case to a
    person with no money moved, never to fill a gap with a guess.
    """
    ticket = read_ticket(ticket_result)

    if ticket.get("merged_into"):
        return _handoff(
            "ticket_merged",
            "the ticket is already merged into %s and a merged ticket takes no reply"
            % ticket["merged_into"],
            ticket,
        )

    text = ticket.get("text")
    if not text:
        return _handoff(
            "missing_message",
            "the ticket result did not contain the customer's message",
            ticket,
        )

    from .tickets import is_refund_request

    if not is_refund_request(text):
        return _handoff(
            "not_a_refund_request",
            "the customer did not ask for a refund",
            ticket,
        )

    requested = parse_amount(text)
    if requested is None:
        return _handoff(
            "missing_amount",
            "the refund request did not state an amount, and nobody said an "
            "absent amount means the full remaining amount",
            ticket,
        )

    if ticket.get("order_id") is None:
        return _handoff(
            "missing_order",
            "the ticket does not identify an order to refund",
            ticket,
            {"requested": requested},
        )

    if payment_result is None:
        return _handoff(
            "missing_payment",
            "the order's payment record was not available",
            ticket,
            {"requested": requested},
        )

    payment = read_payment(payment_result)
    paid = payment.get("paid")
    if paid is None:
        return _handoff(
            "missing_paid_amount",
            "the payment record did not state what the customer paid",
            ticket,
            {"requested": requested},
        )

    remaining = payment.get("remaining")

    # The stated cap is what the customer paid.  A refund also cannot go above
    # what is still refundable on the order, because the payment tool refuses
    # that and money already returned must not be returned again.
    cap = paid if remaining is None else min(paid, remaining)
    if cap <= 0:
        return _handoff(
            "nothing_refundable",
            "the order has no refundable amount left",
            ticket,
            {"requested": requested, "paid": paid, "remaining": remaining},
        )

    amount = min(requested, cap)
    if amount <= 0:
        return _handoff(
            "nothing_refundable",
            "the requested amount is not a positive refund",
            ticket,
            {"requested": requested, "paid": paid, "remaining": remaining},
        )

    kept = requested - amount if requested > amount else 0
    if kept:
        why = ("the customer asked for %s, but the amount paid%s is %s, "
               "so only %s can be refunded under the cap rule"
               % (_money(requested),
                  "" if remaining is None else " and still refundable",
                  _money(cap), _money(amount)))
    else:
        why = ("the customer asked for %s, within what they paid%s, so that "
               "amount is refunded"
               % (_money(requested),
                  "" if remaining is None else " and what remains refundable"))

    return {
        "action": "refund",
        "reason": "refund_up_to_paid",
        "why": why,
        "rules": [policy.RULE_REFUND],
        "rule_ids": [policy.RULE_REFUND_ID],
        "ticket": ticket,
        "requested": requested,
        "paid": paid,
        "remaining": remaining,
        "cap": cap,
        "amount": amount,
        "kept": kept,
    }


def _money(minor: Optional[int]) -> str:
    if minor is None:
        return "unknown"
    sign = "-" if minor < 0 else ""
    minor = abs(int(minor))
    return "%s%s%d.%02d" % (sign, policy.CURRENCY_SYMBOL,
                            minor // policy.CURRENCY_MINOR_PER_UNIT,
                            minor % policy.CURRENCY_MINOR_PER_UNIT)


money = _money
