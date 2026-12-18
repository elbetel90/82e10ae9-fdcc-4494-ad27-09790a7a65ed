"""One delivery, end to end."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, Dict, Mapping, Optional, Tuple

from . import kinds
from .store import Store
from .world import ToolError
from rules import approvals, policy, replies
from rules.refund import decide
from rules.tickets import order_ids_from_search, parse_amount, read_ticket

log = logging.getLogger(__name__)


class Deferred(RuntimeError):
    """The world stayed unavailable past the foreground retry budget."""


class Pipeline:
    def __init__(self, world: Any, store: Optional[Store] = None,
                 deadline: float = 60.0):
        self.world = world
        self.store = store or Store()
        self.deadline = max(0.1, float(deadline))
        self._locks: Dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()
        self._background = set()
        self._background_guard = threading.Lock()

    # ------------------------------------------------------------------ api
    def deliver(self, delivery: Mapping[str, Any]) -> Dict[str, Any]:
        request_id = delivery.get("request_id")
        kind = delivery.get("kind")
        payload = delivery.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}

        try:
            if kind == kinds.TICKET_CREATED:
                ticket_id = kinds.ticket_id_from(payload)
                if not ticket_id:
                    return self._answer(request_id, "handled", "decline")
                return self.handle_ticket(ticket_id, request_id,
                                          delivery.get("virtual_now"))
            if kind == kinds.WEBHOOK:
                return self.handle_webhook(payload, request_id)
            if kinds.schedule_name(kind):
                name = kinds.schedule_name(kind)
                return self._answer(
                    request_id, "handled",
                    "Scheduled job %s is not described by the client's rules; "
                    "acknowledged, doing nothing." % name,
                )
            return self._answer(request_id, "rejected", "unknown kind")
        except Exception:  # never let a delivery kill the server
            log.exception("delivery %s failed", request_id)
            return self._answer(
                request_id, "handled",
                "No further money moved; handed off because the delivery could "
                "not be completed safely.",
            )

    def handle(self, delivery: Mapping[str, Any]) -> Dict[str, Any]:
        """Alias used by callers that describe a delivery as something to handle."""
        return self.deliver(delivery)

    process = handle

    def handle_ticket(self, ticket_id: str, request_id: Any = None,
                      opened_at: Any = None) -> Dict[str, Any]:
        run_key = self._run_key(ticket_id)
        with self._ticket_lock(ticket_id):
            run = self.store.run(run_key)
            if run is not None and run.get("status") == "handled":
                return self._answer(request_id, "handled", run.get("summary") or "")
            if run is not None:
                # Keep the version that applied when the ticket was opened,
                # including any later approval/webhook work for that ticket.
                stored_opened_at = (run.get("decision") or {}).get("opened_at")
                if stored_opened_at is not None:
                    opened_at = stored_opened_at
            with self._background_guard:
                background_running = run_key in self._background
            if (run is not None and run.get("status") == "deferred"
                    and background_running):
                return self._answer(request_id, "deferred", run.get("summary") or "")

            budget = time.monotonic() + self.deadline / 2.0
            try:
                summary, decision = self._execute_ticket(ticket_id, budget,
                                                         opened_at)
            except Deferred:
                summary = (
                    "Deferred: the world stayed unavailable past the retry "
                    "window. The same work will finish in the background with "
                    "the same idempotency keys; no money moved twice."
                )
                self.store.put_run(run_key, "deferred", summary,
                                   {"ticket_id": ticket_id,
                                    "opened_at": opened_at}, ticket_id)
                self._start_background(ticket_id, opened_at)
                return self._answer(request_id, "deferred", summary)

            if isinstance(decision, dict):
                decision.setdefault("opened_at", opened_at)
            self.store.put_run(run_key, "handled", summary, decision, ticket_id)
            return self._answer(request_id, "handled", summary)

    def handle_webhook(self, payload: Mapping[str, Any], request_id: Any = None) -> Dict[str, Any]:
        event, data = kinds.webhook_event(payload)
        if event == kinds.APPROVAL_DECIDED:
            return self._handle_approval_event(data, request_id)
        if event == kinds.REFUND_SETTLED:
            return self._answer(
                request_id, "handled",
                "refund.settled acknowledged; the refund is settled and the "
                "client's rules require no further action.",
            )
        if event is None:
            return self._answer(request_id, "handled",
                                "Webhook without a named event acknowledged; doing nothing.")
        return self._answer(
            request_id, "handled",
            "Webhook %s acknowledged; the client's rules describe no action." % event,
        )

    # --------------------------------------------------------------- ticket
    def _execute_ticket(self, ticket_id: str, deadline_end: Optional[float],
                        opened_at: Any = None) -> Tuple[str, Dict[str, Any]]:
        raw = self._call("helpdesk_get_ticket", {"ticket_id": ticket_id}, deadline_end)
        if self._refused(raw):
            decision = {
                "action": "handoff", "reason": "ticket_unavailable",
                "why": "the help desk did not return the ticket (%s)"
                        % self._refusal_code(raw),
                "rules": [], "ticket": {},
            }
            return replies.handoff_summary(decision), decision

        ticket = read_ticket(raw)
        if ticket.get("merged_into"):
            decision = decide(raw, None)
            return replies.merged_summary(decision), decision

        # Resolve a missing order only through a read-only search, and only
        # when it identifies exactly one order.  Anything ambiguous is handed
        # off: nobody stated what to do with a missing or multiple match.
        if ticket.get("order_id") is None and ticket.get("customer_id") is not None:
            search = self._call(
                "helpdesk_search",
                {"query": str(ticket["customer_id"])},
                deadline_end,
            )
            if not self._refused(search):
                found = order_ids_from_search(search)
                if len(found) == 1:
                    if isinstance(raw, Mapping):
                        raw = dict(raw)
                        raw["order_id"] = found[0]
                    ticket = read_ticket(raw)

        # Decide first without money so non-refund / unreadable / missing-order
        # cases never touch payments.
        preliminary = decide(raw, None)
        if preliminary.get("reason") != "missing_payment":
            decision = preliminary
            return replies.handoff_summary(decision), decision

        order_id = ticket.get("order_id")
        payment = self._call("payments_get", {"order_id": str(order_id)}, deadline_end)
        if self._refused(payment):
            decision = {
                "action": "handoff", "reason": "payment_unavailable",
                "why": "the payment record could not be read (%s)"
                        % self._refusal_code(payment),
                "rules": [], "ticket": ticket,
                "requested": parse_amount(ticket.get("text")),
            }
            return replies.handoff_summary(decision), decision

        decision = decide(raw, payment)
        if decision.get("action") != "refund":
            return replies.handoff_summary(decision), decision

        return self._refund_and_reply(ticket_id, order_id, decision,
                                      deadline_end, opened_at)

    def _refund_and_reply(self, ticket_id: str, order_id: Any,
                          decision: Dict[str, Any],
                          deadline_end: Optional[float],
                          opened_at: Any = None) -> Tuple[str, Dict[str, Any]]:
        amount = int(decision["amount"])
        refund_key = self._idem("refund", ticket_id)
        previous = self.store.effect(refund_key)
        if previous is not None:
            # A previous attempt already moved money for this ticket.  Never
            # move more, even if the ticket later asks for a different amount.
            old_amount = int(previous.get("amount_cents") or amount)
            if old_amount != amount:
                requested = decision.get("requested") or old_amount
                decision = dict(decision)
                decision["amount"] = old_amount
                decision["kept"] = max(0, requested - old_amount)
            refund_result = (previous.get("data") or {}).get("response", {})
        else:
            reason = ("Refund for ticket %s: %s" % (ticket_id, decision.get("why") or
                      "customer requested a refund"))
            refund_result = self._call(
                "payments_refund",
                {
                    "amount": amount,
                    "idempotency_key": refund_key,
                    "order_id": str(order_id),
                    "reason": reason[:2000],
                },
                deadline_end,
            )
            if self._refused(refund_result):
                code = self._refusal_code(refund_result)
                decision = dict(decision)
                decision.update({
                    "action": "handoff",
                    "reason": "refund_refused_%s" % code,
                    "why": ("the payment system refused the refund (%s); no "
                            "money moved" % code),
                })
                return replies.handoff_summary(decision), decision
            self.store.add_effect(
                refund_key, amount, "refund",
                {"order_id": str(order_id), "request": {
                    "amount": amount, "order_id": str(order_id),
                    "idempotency_key": refund_key, "reason": reason[:2000],
                }, "response": refund_result},
            )

        reply_key = self._idem("reply", ticket_id)
        reply_note = ""
        if self.store.effect(reply_key) is not None:
            reply_note = "Reply was already sent."
        else:
            text = replies.refund_reply(decision, order_id)
            reply_result = self._call(
                "helpdesk_reply",
                {"idempotency_key": reply_key, "text": text,
                 "ticket_id": ticket_id},
                deadline_end,
            )
            if self._refused(reply_result):
                code = self._refusal_code(reply_result)
                reply_note = (
                    "The customer reply was refused (%s); it was not retried "
                    "because the ticket no longer accepts replies." % code
                )
            else:
                self.store.add_effect(
                    reply_key, 0, "reply",
                    {"ticket_id": ticket_id, "response": reply_result},
                )
                reply_note = "Reply sent to the customer."

        notice_note = self._post_refund_notice(ticket_id, order_id, decision,
                                               deadline_end, opened_at)
        summary = replies.refund_summary(decision, order_id)
        if notice_note and notice_note not in summary:
            summary = "%s %s" % (summary, notice_note)
        if reply_note and reply_note not in summary:
            summary = "%s %s" % (summary, reply_note)
        return summary, decision

    def _post_refund_notice(self, ticket_id: str, order_id: Any,
                            decision: Dict[str, Any],
                            deadline_end: Optional[float],
                            opened_at: Any) -> str:
        channel = policy.refund_notification_channel(opened_at)
        if not channel:
            return ""
        notice_key = self._idem("refund-notice", ticket_id)
        if self.store.effect(notice_key) is not None:
            return "Refund was already posted to #%s." % channel
        text = replies.refund_notice(decision, order_id, ticket_id)
        result = self._call(
            "teamchat_post",
            {"channel": channel, "idempotency_key": notice_key, "text": text},
            deadline_end,
        )
        if self._refused(result):
            return "The refund notice to #%s was refused (%s)." % (
                channel, self._refusal_code(result))
        self.store.add_effect(
            notice_key, 0, "refund_notice",
            {"ticket_id": ticket_id, "response": result},
        )
        return "Refund posted to #%s." % channel

    # ------------------------------------------------------------- webhooks
    def _handle_approval_event(self, data: Mapping[str, Any],
                               request_id: Any) -> Dict[str, Any]:
        decision = approvals.read_decision({"data": data})
        approval_id_value = decision.get("approval_id")
        stored = self.store.approval(str(approval_id_value)) if approval_id_value else None
        if stored is None:
            # An approval this app never requested.  It is still a known event.
            return self._answer(
                request_id, "handled",
                "approval.decided acknowledged for approval %s; no matching "
                "approval was requested by this app, so nothing is due."
                % (approval_id_value or decision.get("subject") or "unknown"),
            )
        if decision.get("decision") == "rejected":
            self.store.put_approval(
                str(approval_id_value), {"event": data}, stored.get("ticket_id"),
                stored.get("subject"), stored.get("amount_cents"), "rejected",
            )
            return self._answer(
                request_id, "handled",
                "Approval %s was rejected; no money moved for ticket %s."
                % (approval_id_value, stored.get("ticket_id")),
            )
        self.store.put_approval(
            str(approval_id_value), {"event": data}, stored.get("ticket_id"),
            stored.get("subject"), stored.get("amount_cents"), "approved",
        )
        if stored.get("ticket_id"):
            ticket_id = str(stored["ticket_id"])
            run = self.store.run(self._run_key(ticket_id))
            opened_at = (run.get("decision") or {}).get("opened_at") if run else None
            return self.handle_ticket(ticket_id, request_id, opened_at)
        return self._answer(request_id, "handled",
                            "Approval %s recorded." % approval_id_value)

    # ---------------------------------------------------------------- world
    def _call(self, name: str, arguments: Mapping[str, Any],
              deadline_end: Optional[float]) -> Any:
        delay = 0.05
        while True:
            try:
                return self.world.call(name, dict(arguments))
            except ToolError as exc:
                if not getattr(exc, "retryable", True):
                    raise
                now = time.monotonic()
                if deadline_end is not None and now >= deadline_end:
                    raise Deferred(str(exc))
                wait = delay
                if deadline_end is not None:
                    wait = min(wait, max(0.0, deadline_end - now))
                if wait > 0:
                    time.sleep(wait)
                delay = min(delay * 2.0, 10.0)

    @staticmethod
    def _refused(value: Any) -> bool:
        return isinstance(value, Mapping) and value.get("refused") is True

    @staticmethod
    def _refusal_code(value: Any) -> str:
        if isinstance(value, Mapping):
            return str(value.get("error") or "unknown")
        return "unknown"

    # ----------------------------------------------------------- background
    def _start_background(self, ticket_id: str, opened_at: Any = None) -> None:
        key = self._run_key(ticket_id)
        with self._background_guard:
            if key in self._background:
                return
            self._background.add(key)

        def runner() -> None:
            try:
                existing = self.store.run(key)
                if existing is not None and existing.get("status") == "handled":
                    return
                summary, decision = self._execute_ticket(ticket_id, None,
                                                         opened_at)
                if isinstance(decision, dict):
                    decision.setdefault("opened_at", opened_at)
                self.store.put_run(key, "handled", summary, decision, ticket_id)
            except Exception:
                log.exception("background work for ticket %s failed", ticket_id)
                summary = ("No further money moved; handed off because the "
                           "background retry could not finish safely.")
                self.store.put_run(key, "handled", summary,
                                   {"ticket_id": ticket_id}, ticket_id)
            finally:
                with self._background_guard:
                    self._background.discard(key)

        threading.Thread(target=runner, name="ticket-%s" % ticket_id,
                         daemon=True).start()

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _run_key(ticket_id: str) -> str:
        return "ticket:%s" % ticket_id

    @staticmethod
    def _idem(action: str, ticket_id: str) -> str:
        key = "%s:%s" % (action, ticket_id)
        if len(key) <= 200:
            return key
        digest = hashlib.sha256(str(ticket_id).encode("utf-8")).hexdigest()
        return "%s:%s" % (action, digest)

    @staticmethod
    def _answer(request_id: Any, status: str, summary: str) -> Dict[str, Any]:
        return {"request_id": request_id, "status": status, "summary": summary}

    def _ticket_lock(self, ticket_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(ticket_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[ticket_id] = lock
            return lock
