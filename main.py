import sys, json, uuid
from datetime import datetime, timezone, timedelta

# Hard‑coded policy parameters (mirrors the ProductMold policy_params)
POLICY = {
    "test_mode_only": True,
    "idempotency_required": True,
    "standard_window_days": 14,
    "window_days": 14,
    "late_window_days": 60,
    "defect_window_days": 365,
    "approval_limit_usd": 300.0,
    "fee_usd": 0.0,
    "label_fee_usd": 0.0,
    "incomplete_deduction_pct": 0.0,
    "deduction_pct": 0.0,
    "late_credit_bonus_pct": 0.0,
    "bonus_pct": 0.0,
    "max_history_count": 3,
    "approval_channel": "#it-ops",
    "reply_signature": "\u2014 Automated Refund Bot",
    "loan_max_duration_days": 14,
    "hardware_approval_amount_usd": 300,
    "use_idempotency_key": True,
    "schedule_overdue_check": "daily",
    "virtual_now": "2026-12-15T11:00:00Z",
    "refund_amount_limit_usd": None,
    "refund_product_categories_excluded": [],
    "refund_time_window_days": None,
    "escalation_channels": ["#it-ops"]
}

def iso_to_dt(iso_str: str) -> datetime:
    """Convert an ISO‑8601 string to a timezone‑aware datetime (UTC)."""
    return datetime.fromisoformat(iso_str.replace('Z', '+00:00')).astimezone(timezone.utc)

def now_from_payload(virtual_now: str) -> datetime:
    return iso_to_dt(virtual_now)

def handle_health(request_id):
    response = {"id": request_id, "result": {"ok": True}}
    print(json.dumps(response), flush=True)

def handle_deliver(request_id, params):
    kind = params.get("kind")
    virtual_now = params.get("virtual_now")
    payload = params.get("payload", {})
    now = now_from_payload(virtual_now) if virtual_now else datetime.now(timezone.utc)

    # Default response if we fall through
    status = "rejected"
    summary = f"v1 – Unsupported kind '{kind}'."

    # ---------- Refund handling ----------
    if kind == "refund_requested":
        amount = payload.get("amount_usd", 0)
        category = payload.get("product_category", "")
        request_time_iso = payload.get("request_time")
        request_time = iso_to_dt(request_time_iso) if request_time_iso else now
        # Apply policy limits (if any are defined)
        amount_ok = (POLICY["refund_amount_limit_usd"] is None) or (amount <= POLICY["refund_amount_limit_usd"])
        category_ok = category not in POLICY["refund_product_categories_excluded"]
        time_ok = True
        if POLICY["refund_time_window_days"] is not None:
            delta = now - request_time
            time_ok = delta.days <= POLICY["refund_time_window_days"]
        if amount_ok and category_ok and time_ok:
            # Auto‑handle refund
            status = "handled"
            summary = f"v1 – Refund of ${amount:.2f} handled automatically."
            # Optionally send a helpdesk reply (notification). We emit a world.call notification.
            cid = str(uuid.uuid4())
            notif = {
                "id": cid,
                "method": "world.call",
                "params": {
                    "tool_name": "helpdesk_reply",
                    "arguments": {
                        "ticket_id": payload.get("ticket_id"),
                        "message": f"Your refund of ${amount:.2f} has been processed. {POLICY['reply_signature']}"
                    },
                    "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
                }
            }
            print(json.dumps(notif), flush=True)
            # Read the (ignored) response line to keep the stream in sync
            _ = sys.stdin.readline()
        else:
            # Escalate to human
            status = "deferred"
            summary = f"v1 – Refund of ${amount:.2f} requires manual review."
            cid = str(uuid.uuid4())
            notif = {
                "id": cid,
                "method": "world.call",
                "params": {
                    "tool_name": "helpdesk_note",
                    "arguments": {
                        "ticket_id": payload.get("ticket_id"),
                        "note": f"Refund request exceeds policy limits (amount_ok={amount_ok}, category_ok={category_ok}, time_ok={time_ok})."
                    },
                    "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
                }
            }
            print(json.dumps(notif), flush=True)
            _ = sys.stdin.readline()

    # ---------- Hardware purchase approval ----------
    elif kind == "hardware_purchase_requested":
        amount = payload.get("amount_usd", 0)
        if amount > POLICY["hardware_approval_amount_usd"]:
            # Need human approval via teamchat
            status = "deferred"
            summary = f"v1 – Purchase of ${amount:.2f} exceeds ${POLICY['hardware_approval_amount_usd']:.0f} limit; approval requested."
            cid = str(uuid.uuid4())
            notif = {
                "id": cid,
                "method": "world.call",
                "params": {
                    "tool_name": "teamchat_request_approval",
                    "arguments": {
                        "channel": POLICY["approval_channel"],
                        "message": f"Approval needed for hardware purchase of ${amount:.2f}.",
                        "request_id": payload.get("request_id")
                    },
                    "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
                }
            }
            print(json.dumps(notif), flush=True)
            _ = sys.stdin.readline()
        else:
            # Auto‑approve
            status = "handled"
            summary = f"v1 – Hardware purchase of ${amount:.2f} auto‑approved."
            cid = str(uuid.uuid4())
            notif = {
                "id": cid,
                "method": "world.call",
                "params": {
                    "tool_name": "helpdesk_set_status",
                    "arguments": {
                        "ticket_id": payload.get("ticket_id"),
                        "status": "approved"
                    },
                    "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
                }
            }
            print(json.dumps(notif), flush=True)
            _ = sys.stdin.readline()

    # ---------- Overdue loan check (scheduled) ----------
    elif kind == "schedule.overdue_check":
        # Retrieve active loans
        cid = str(uuid.uuid4())
        request = {
            "id": cid,
            "method": "world.call",
            "params": {
                "tool_name": "loans_list_active",
                "arguments": {},
                "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
            }
        }
        print(json.dumps(request), flush=True)
        response_line = sys.stdin.readline()
        try:
            resp = json.loads(response_line)
            loans = resp.get("result", [])
        except Exception:
            loans = []
        overdue = []
        max_days = POLICY["loan_max_duration_days"]
        for loan in loans:
            start_iso = loan.get("start_time")
            if not start_iso:
                continue
            start = iso_to_dt(start_iso)
            if now - start > timedelta(days=max_days):
                overdue.append(loan)
        # Notify about each overdue loan
        for loan in overdue:
            cid2 = str(uuid.uuid4())
            notif = {
                "id": cid2,
                "method": "world.call",
                "params": {
                    "tool_name": "teamchat_post",
                    "arguments": {
                        "channel": POLICY["approval_channel"],
                        "message": f"Loan {loan.get('loan_id')} is overdue (>{max_days} days)."
                    },
                    "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
                }
            }
            print(json.dumps(notif), flush=True)
            _ = sys.stdin.readline()
        status = "handled"
        summary = f"v1 – Processed {len(overdue)} overdue loans."

    # ---------- Loan assignment ----------
    elif kind == "loan_assigned":
        asset_id = payload.get("asset_id")
        user_id = payload.get("user_id")
        cid = str(uuid.uuid4())
        notif = {
            "id": cid,
            "method": "world.call",
            "params": {
                "tool_name": "assets_assign_loan",
                "arguments": {"asset_id": asset_id, "user_id": user_id},
                "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
            }
        }
        print(json.dumps(notif), flush=True)
        _ = sys.stdin.readline()
        status = "handled"
        summary = f"v1 – Assigned asset {asset_id} to user {user_id}."

    # ---------- Approval outcomes ----------
    elif kind == "approval_granted":
        request_id = payload.get("request_id")
        cid = str(uuid.uuid4())
        notif = {
            "id": cid,
            "method": "world.call",
            "params": {
                "tool_name": "helpdesk_set_status",
                "arguments": {"ticket_id": request_id, "status": "approved"},
                "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
            }
        }
        print(json.dumps(notif), flush=True)
        _ = sys.stdin.readline()
        status = "handled"
        summary = f"v1 – Approval granted for request {request_id}."

    elif kind == "approval_denied":
        request_id = payload.get("request_id")
        cid = str(uuid.uuid4())
        notif = {
            "id": cid,
            "method": "world.call",
            "params": {
                "tool_name": "helpdesk_set_status",
                "arguments": {"ticket_id": request_id, "status": "rejected"},
                "idempotency_key": str(uuid.uuid4()) if POLICY["use_idempotency_key"] else None
            }
        }
        print(json.dumps(notif), flush=True)
        _ = sys.stdin.readline()
        status = "handled"
        summary = f"v1 – Approval denied for request {request_id}."

    # ---------- Fallback for any other kind ----------
    else:
        status = "rejected"
        summary = f"v1 – No action for kind '{kind}'."

    response = {"id": request_id, "result": {"status": status, "summary": summary}}
    print(json.dumps(response), flush=True)

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})
        if method == "health":
            handle_health(req_id)
        elif method == "deliver":
            handle_deliver(req_id, params)
        else:
            # Unknown method – respond with error-like rejected status
            resp = {"id": req_id, "result": {"status": "rejected", "summary": f"v1 – Unknown method '{method}'."}}
            print(json.dumps(resp), flush=True)

if __name__ == "__main__":
    main()
