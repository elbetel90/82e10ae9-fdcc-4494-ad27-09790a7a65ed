"""Customer replies and delivery summaries that name the rules used."""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import policy
from .refund import money


_RULE_IDS = {
    policy.RULE_REFUND: policy.RULE_REFUND_ID,
    policy.RULE_REPLY: policy.RULE_REPLY_ID,
}


def _rule_line(rules) -> str:
    seen = []
    for rule in rules:
        if rule and rule not in seen:
            seen.append(rule)
    named = []
    for rule in seen:
        ident = _RULE_IDS.get(rule)
        named.append(("%s: %s" % (ident, rule)) if ident else rule)
    return "Rules applied: " + " | ".join(named)


def refund_reply(decision: Dict[str, Any], order_id: Any) -> str:
    amount = decision["amount"]
    requested = decision.get("requested")
    kept = decision.get("kept") or 0
    rules = [policy.RULE_REFUND, policy.RULE_REPLY]
    lines = [
        "We have refunded %s to the original payment method for order %s."
        % (money(amount), order_id),
    ]
    if kept and requested is not None:
        lines.append(
            "You asked for %s; %s was kept because %s."
            % (money(requested), money(kept),
               "the refund is capped at what you paid"
               if decision.get("remaining") is None
               else "the refund is capped at what you paid and what is still refundable")
        )
    else:
        lines.append("No amount was kept; the full amount requested was refunded.")
    lines.append("The refund has been accepted and will settle with your payment provider.")
    lines.append(_rule_line(rules))
    text = "\n".join(lines)
    return text[:2000]


def refund_notice(decision: Dict[str, Any], order_id: Any, ticket_id: Any) -> str:
    amount = decision["amount"]
    requested = decision.get("requested")
    kept = decision.get("kept") or 0
    line = "Refund of %s for order %s (ticket %s)." % (
        money(amount), order_id, ticket_id)
    if kept and requested is not None:
        line += " Requested %s; %s was kept under the paid cap." % (
            money(requested), money(kept))
    return line[:2000]


def refund_summary(decision: Dict[str, Any], order_id: Any) -> str:
    amount = decision["amount"]
    requested = decision.get("requested")
    kept = decision.get("kept") or 0
    parts = [
        "Refunded %s for order %s." % (money(amount), order_id),
    ]
    if kept:
        parts.append(
            "Requested %s; %s was kept because the amount paid%s is %s."
            % (money(requested), money(kept),
               "" if decision.get("remaining") is None else " and still refundable",
               money(decision.get("cap")))
        )
    else:
        parts.append("Requested %s; no amount was kept." % money(requested))
    parts.append("Reply sent to the customer.")
    parts.append(_rule_line([policy.RULE_REFUND, policy.RULE_REPLY]))
    return " ".join(parts)


def handoff_summary(decision: Dict[str, Any]) -> str:
    ticket = decision.get("ticket") or {}
    subject = ticket.get("order_id")
    where = " for order %s" % subject if subject else ""
    reason = decision.get("reason", "undecidable")
    why = decision.get("why") or "the case is not covered by a stated rule"
    return (
        "No money moved (%s). Handed off%s because %s. Safe course for the "
        "unstated case (%s): a person decides; no rule required an approval. %s"
        % (money(0), where, why, reason,
           _rule_line(decision.get("rules") or []))
    ).strip()


def merged_summary(decision: Dict[str, Any]) -> str:
    return handoff_summary(decision)


def no_action_summary(decision: Dict[str, Any]) -> str:
    return handoff_summary(decision)


def generic_summary(text: str, amount_minor: Optional[int] = None) -> str:
    if amount_minor is None:
        return text
    return "%s Amount: %s." % (text, money(amount_minor))
