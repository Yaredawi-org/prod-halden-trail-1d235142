import sys
import json
import datetime
import os
import hashlib

POLICY_PATH = os.path.join(os.path.dirname(__file__), "policy.json")


def load_policy():
    """Load the static policy configuration from policy.json"""
    try:
        with open(POLICY_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        # Fallback to empty dict if the file cannot be read
        return {}


def _print_json(obj):
    """Utility to write a JSON line to stdout and flush immediately."""
    print(json.dumps(obj, separators=(',', ':')), flush=True)


def respond(req_id, result):
    _print_json({"id": req_id, "result": result})


def _call_world(tool_name, arguments, call_id):
    """Emit a world.call notification and wait for its response line.
    The caller is responsible for handling the response (or ignoring it).
    """
    request = {
        "id": call_id,
        "method": "world.call",
        "params": {
            "tool_name": tool_name,
            "arguments": arguments
        }
    }
    _print_json(request)
    # Read the response line from stdin (blocking). If the harness does not send a response, we just return an empty dict.
    response_line = sys.stdin.readline()
    if not response_line:
        return {}
    try:
        resp = json.loads(response_line)
        return resp.get("result", {})
    except Exception:
        return {}


def handle_deliver(req_id, params, policy):
    kind = params.get("kind")
    virtual_now = params.get("virtual_now")
    payload = params.get("payload", {})
    try:
        # ---------- ticket.created ----------
        if kind == "ticket.created":
            ticket_id = payload.get("ticket_id")
            if ticket_id:
                _call_world(
                    "helpdesk_reply",
                    {
                        "ticket_id": ticket_id,
                        "message": "Your ticket has been received and is being processed.",
                        "idempotency_key": f"{req_id}-reply"
                    },
                    f"{req_id}-reply"
                )
            summary = "v1 – Ticket acknowledged."
            status = "handled"

        # ---------- refund_requested ----------
        elif kind == "refund_requested":
            amount = payload.get("amount_usd", 0)
            category = payload.get("product_category")
            limit = policy.get("refund_amount_limit_usd")
            # If a limit is defined and the amount exceeds it, we must escalate.
            if limit is not None and amount > limit:
                _call_world(
                    "teamchat_request_approval",
                    {
                        "channel": policy.get("approval_channel", "#it-ops"),
                        "message": f"Refund request of ${amount:.2f} requires approval.",
                        "idempotency_key": f"{req_id}-escalate"
                    },
                    f"{req_id}-escalate"
                )
                summary = f"v1 – Refund of ${amount:.2f} escalated."
                status = "deferred"
            else:
                # Auto‑approve the refund.
                ticket_id = payload.get("ticket_id")
                _call_world(
                    "helpdesk_reply",
                    {
                        "ticket_id": ticket_id,
                        "message": f"Refund of ${amount:.2f} approved. {policy.get('reply_signature', '')}",
                        "idempotency_key": f"{req_id}-reply"
                    },
                    f"{req_id}-reply"
                )
                summary = f"v1 – Refund of ${amount:.2f} handled."
                status = "handled"

        # ---------- hardware_purchase_requested ----------
        elif kind == "hardware_purchase_requested":
            amount = payload.get("amount_usd", 0)
            if amount > policy.get("approval_limit_usd", 300):
                _call_world(
                    "teamchat_request_approval",
                    {
                        "channel": policy.get("approval_channel", "#it-ops"),
                        "message": f"Hardware purchase of ${amount:.2f} requires approval.",
                        "idempotency_key": f"{req_id}-approval"
                    },
                    f"{req_id}-approval"
                )
                summary = f"v1 – Hardware purchase of ${amount:.2f} escalated."
                status = "deferred"
            else:
                # Auto‑provision (placeholder – no external call needed).
                summary = f"v1 – Hardware purchase of ${amount:.2f} auto‑approved."
                status = "handled"

        # ---------- schedule.overdue_check ----------
        elif kind == "schedule.overdue_check":
            # Retrieve active loans.
            loans = _call_world(
                "loans_list_active",
                {},
                f"{req_id}-list"
            )
            # Ensure we have a list; the harness may return a dict with a 'loans' key.
            if isinstance(loans, dict) and "loans" in loans:
                loans = loans["loans"]
            if not isinstance(loans, list):
                loans = []
            now_dt = datetime.datetime.fromisoformat(virtual_now.replace("Z", "+00:00"))
            max_days = policy.get("loan_max_duration_days", 14)
            overdue = []
            for loan in loans:
                start_iso = loan.get("start_time")
                if not start_iso:
                    continue
                try:
                    start_dt = datetime.datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
                except Exception:
                    continue
                if (now_dt - start_dt).days > max_days:
                    overdue.append(loan)
            if overdue:
                msg = f"Overdue loans detected: {len(overdue)} item(s)."
                _call_world(
                    "teamchat_post",
                    {
                        "channel": policy.get("approval_channel", "#it-ops"),
                        "message": msg,
                        "idempotency_key": f"{req_id}-post"
                    },
                    f"{req_id}-post"
                )
                summary = "v1 – Overdue check posted."
                status = "handled"
            else:
                summary = "v1 – No overdue loans."
                status = "handled"

        # ---------- approval.decided ----------
        elif kind == "approval.decided":
            # The harness expects exactly one approval request per decision.
            decision = payload.get("decision")
            request_id = payload.get("request_id")
            # Record the decision as a note.
            _call_world(
                "helpdesk_note",
                {
                    "ticket_id": request_id,
                    "note": f"Approval decision: {decision}",
                    "idempotency_key": f"{req_id}-note"
                },
                f"{req_id}-note"
            )
            summary = f"v1 – Approval decision '{decision}' recorded."
            status = "handled"

        # ---------- fallback for unhandled kinds ----------
        else:
            summary = f"v1 – No action for kind '{kind}'."
            status = "handled"

        respond(req_id, {"status": status, "summary": summary})
    except Exception as exc:
        # Any unexpected error results in a rejected status.
        respond(req_id, {"status": "rejected", "summary": f"v1 – Exception: {str(exc)}"})


def main():
    policy = load_policy()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            # Skip malformed lines.
            continue
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params", {})
        if method == "health":
            respond(req_id, {"ok": True})
        elif method == "deliver":
            handle_deliver(req_id, params, policy)
        else:
            respond(req_id, {"status": "rejected", "summary": "v1 – Unknown method"})


if __name__ == "__main__":
    main()
