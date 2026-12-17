import sys,json,datetime,os,itertools

def load_policy():
    try:
        with open(os.path.join(os.path.dirname(__file__),'policy.json')) as f:
            return json.load(f)
    except Exception:
        return {}

policy=load_policy()
id_counter=itertools.count(1)
processed_idempotency=set()

def send_world_call(tool_name,arguments,idempotency_key):
    cid=next(id_counter)
    call={"id":cid,"method":"world.call","params":{"tool_name":tool_name,"arguments":arguments,"idempotency_key":idempotency_key}}
    print(json.dumps(call),flush=True)
    for line in sys.stdin:
        line=line.strip()
        if not line:
            continue
        resp=json.loads(line)
        if resp.get("id")==cid:
            return resp.get("result")
    return None

def handle_refund(req_id,payload,virtual_now):
    amount=payload.get("amount_usd")
    limit=policy.get("refund_amount_limit_usd")
    if limit is not None and amount is not None and amount>limit:
        return "deferred","Refund amount exceeds limit, escalated."
    message=payload.get("message","Your refund has been processed.")+" "+policy.get("reply_signature","")
    args={"ticket_id":payload.get("ticket_id"),"message":message}
    ik=f"{req_id}-helpdesk_reply"
    send_world_call("helpdesk_reply",args,ik)
    args2={"ticket_id":payload.get("ticket_id"),"status":"closed"}
    ik2=f"{req_id}-set_status"
    send_world_call("helpdesk_set_status",args2,ik2)
    return "handled","Refund handled automatically."

def handle_overdue(req_id,virtual_now):
    result=send_world_call("loans_list_active",{},f"{req_id}-list_loans")
    loans=result.get("loans",[]) if result else []
    now=datetime.datetime.fromisoformat(virtual_now.replace("Z","+00:00"))
    max_days=policy.get("loan_max_duration_days",14)
    overdue=[]
    for loan in loans:
        start=loan.get("assigned_at")
        if not start:
            continue
        start_dt=datetime.datetime.fromisoformat(start.replace("Z","+00:00"))
        due=start_dt+datetime.timedelta(days=max_days)
        if now>due:
            overdue.append(loan)
    for loan in overdue:
        msg=f"Loan {loan.get('loan_id')} is overdue."
        args={"channel":policy.get("approval_channel","#it-ops"),"message":msg}
        send_world_call("teamchat_post",args,f"{req_id}-overdue-{loan.get('loan_id')}")
    return "handled",f"Processed {len(overdue)} overdue loans."

def handle_hardware(req_id,payload,virtual_now):
    amount=payload.get("amount_usd",0)
    limit=policy.get("approval_limit_usd",300)
    if amount>limit:
        args={"channel":policy.get("approval_channel","#it-ops"),"request_id":payload.get("request_id"),"amount_usd":amount}
        send_world_call("teamchat_request_approval",args,f"{req_id}-approval")
        return "deferred","Hardware purchase requires approval."
    else:
        args={"asset_id":payload.get("asset_id")}
        send_world_call("assets_assign_loan",args,f"{req_id}-assign")
        return "handled","Hardware purchase auto-provisioned."

def main():
    for line in sys.stdin:
        line=line.strip()
        if not line:
            continue
        try:
            req=json.loads(line)
        except:
            continue
        method=req.get("method")
        req_id=req.get("id")
        if method=="health":
            resp={"id":req_id,"result":{"ok":True}}
            print(json.dumps(resp),flush=True)
        elif method=="deliver":
            params=req.get("params",{})
            kind=params.get("kind")
            virtual_now=params.get("virtual_now")
            payload=params.get("payload",{})
            if kind=="refund_requested":
                status,summary=handle_refund(req_id,payload,virtual_now)
            elif kind=="schedule.overdue_check":
                status,summary=handle_overdue(req_id,virtual_now)
            elif kind=="hardware_purchase_requested":
                status,summary=handle_hardware(req_id,payload,virtual_now)
            else:
                status,summary="handled","No action for kind."
            resp={"id":req_id,"result":{"status":status,"summary":summary}}
            print(json.dumps(resp),flush=True)
        else:
            resp={"id":req_id,"error":{"code":-32601,"message":"Method not found"}}
            print(json.dumps(resp),flush=True)

if __name__=="__main__":
    main()
