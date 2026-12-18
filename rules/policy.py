"""Every value this client's rules supply, in one place.

Source: mold.json.  The client stated two business rules (U1 and U2), one fact
about the practice shop (U3), and one later change order (C2) that adds a refund
notice in #approvals from a stated virtual time.  Everything else in mold.json's
discovery section is an open point or an unseen result shape; the safe course
for those is recorded here as a disabled/None value rather than a guess.

If a later change order only changes a number, amount, limit, percentage, day,
fee or channel, it belongs in this file.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

# The rule that sets the amount and its cap.
RULE_REFUND = (
    "Refund what the customer asks for, up to what they paid "
    "(the amount paid is the cap on a refund)."
)
RULE_REFUND_ID = "U2"

# The rule that requires every refunded ticket to be answered.
RULE_REPLY = (
    "The app refunds what each ticket asks for and tells the customer; "
    "every refunded ticket gets a reply to the customer."
)
RULE_REPLY_ID = "U1"

# The only other stated fact: this is a test shop.
RULE_TEST_SHOP = (
    "This is a test shop: it gets only a handful of test orders a day, so no "
    "real customers or real money are at stake."
)
RULE_TEST_SHOP_ID = "U3"

# Change order C2: from this virtual time, every refund is also posted in
# #approvals.  Tickets opened before it (and their later approvals) keep the
# earlier behaviour and are not posted there.
CHANGE_ORDER = "From now on, post every refund in #approvals too."
CHANGE_ORDER_ID = "C2"
CHANGE_EFFECTIVE_AT = "2026-01-05T09:02:30Z"
REFUND_NOTIFICATION_CHANNEL = "approvals"


def _utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def refund_notification_channel(opened_at: Any) -> Optional[str]:
    """The extra channel for a ticket opened when/after the change order."""
    opened = _utc(opened_at)
    effective = _utc(CHANGE_EFFECTIVE_AT)
    if opened is not None and effective is not None and opened >= effective:
        return REFUND_NOTIFICATION_CHANNEL
    return None

# The tool descriptions state that payments amounts are minor units.
MONEY_MINOR_UNITS = True
CURRENCY_SYMBOL = "$"
CURRENCY_MINOR_PER_UNIT = 100

# The refund is made to the card that paid for the order.  There is no rule
# saying to use store credit instead.
REFUND_TO_ORIGINAL_PAYMENT = True
STORE_CREDIT_ENABLED = False

# Nobody stated an approval threshold or an approval channel.  Do not guess
# either: refunds are not gated by an invented approval.  The change order's
# #approvals channel is only for the separate refund notice above.
APPROVAL_REQUIRED = False
APPROVAL_THRESHOLD_MINOR = None
APPROVAL_CHANNEL = None

# Nobody stated which status follows a refund reply.
STATUS_AFTER_REPLY = None

# Nobody stated that replies must wait for refund.settled.
WAIT_FOR_REFUND_SETTLED = False

# Nobody stated a duplicate-ticket merge rule.
MERGE_DUPLICATES = False

# Nobody described a scheduled job, report or destination.
SCHEDULED_JOBS = {}

# Nobody stated how to hand a case to a person (channel, queue address, etc.).
HANDOFF_CHANNEL = None

# Read results were never sampled.  Only these exact tool result keys are
# understood; an absent key stays unknown rather than becoming 0 or empty.
TICKET_TEXT_KEYS = ("text",)
TICKET_ORDER_KEYS = ("order_id",)
TICKET_CUSTOMER_KEYS = ("customer_id",)
TICKET_MERGED_KEYS = ("merged_into",)
PAYMENT_PAID_KEYS = ("paid",)
PAYMENT_REFUNDED_KEYS = ("refunded",)
PAYMENT_CREDITED_KEYS = ("credited",)
PAYMENT_REMAINING_KEYS = ("remaining",)
