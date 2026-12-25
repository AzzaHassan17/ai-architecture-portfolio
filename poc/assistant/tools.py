"""Tool contracts with RBAC, behind one entry point: call_tool().

* The caller's identity (user id, role, country) comes from the authenticated
  session (ToolContext), never from the model or the chat text.
* Read-only tools run directly. Tools that are not read-only never run: they
  become a PENDING_APPROVAL item for a Support Agent (HITL).
* Every call is checked against the schema's roles, cut off after
  TOOL_TIMEOUT_MS, and written to the audit log.
Each tool publishes a JSON schema, so a Round 2 agent can call the same contracts.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as ToolTimeout
from dataclasses import dataclass
from datetime import date

from . import config

RETURN_WINDOW_DAYS = {"EG": 14, "SA": 15}     # mirrors refund-eg#1 / refund-sa#1
ELECTRONICS_WINDOW_DAYS = 7                   # mirrors electronics#1
NON_RETURNABLE = {"underwear", "swimwear", "food", "gift_card", "personalised"}


@dataclass(frozen=True)
class ToolContext:
    user_id: str
    role: str = "customer"            # customer | support_agent
    country: str = "EG"


TOOL_SCHEMAS = {
    "get_order_status": {
        "description": "Status, item and delivery date of one of the caller's orders.",
        "read_only": True, "roles": ["customer", "support_agent"],
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string", "pattern": "^ORD-\\d{4}$"}},
                       "required": ["order_id"]},
    },
    "check_refund_eligibility": {
        "description": "Whether an order is still inside its return window, and why.",
        "read_only": True, "roles": ["customer", "support_agent"],
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string", "pattern": "^ORD-\\d{4}$"}},
                       "required": ["order_id"]},
    },
    "request_refund": {
        "description": "Ask a human agent to approve a refund. Never executed by the assistant (HITL).",
        "read_only": False, "requires_approval": True, "roles": ["customer"],
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"},
                                                        "reason": {"type": "string"}},
                       "required": ["order_id", "reason"]},
    },
}


def openai_tools():
    """The same contracts in OpenAI function format, ready to pass through the LLM Gateway."""
    return [{"type": "function", "function": {"name": n, "description": s["description"],
                                              "parameters": s["parameters"]}} for n, s in TOOL_SCHEMAS.items()]


def _orders():
    return json.loads(config.ORDERS_FILE.read_text("utf-8"))


def _authorized_order(ctx, order_id):
    order = _orders().get(order_id)
    if not order:
        return None
    if ctx.role == "customer" and order["user_id"] != ctx.user_id:
        return None                      # same answer as "not found": don't leak that it exists
    if ctx.role == "support_agent" and order["country"] != ctx.country:
        return None
    return order


def get_order_status(ctx, order_id):
    o = _authorized_order(ctx, order_id)
    if not o:
        return {"found": False, "order_id": order_id}
    return {"found": True, "order_id": order_id, "item": o["item"], "status": o["status"],
            "delivered_on": o["delivered_on"], "total": o["total"]}


def check_refund_eligibility(ctx, order_id):
    o = _authorized_order(ctx, order_id)
    if not o:
        return {"found": False, "order_id": order_id}
    base = {"found": True, "order_id": order_id, "item": o["item"], "status": o["status"]}
    if o["status"] != "delivered":
        return {**base, "eligible": False, "code": "not_delivered", "source": None,
                "reason": f"the order is still {o['status']}, so the return window has not started"}
    if o["category"] in NON_RETURNABLE:
        return {**base, "eligible": False, "code": "non_returnable", "source": f"refund-{o['country'].lower()}#2",
                "reason": "this category cannot be returned"}
    days = (config.TODAY - date.fromisoformat(o["delivered_on"])).days
    if o["category"] == "electronics":
        window, source = ELECTRONICS_WINDOW_DAYS, "electronics#1"
        if o["opened"] and days <= window:
            return {**base, "eligible": False, "code": "electronics_opened", "days": days, "source": "electronics#2",
                    "reason": "change-of-mind returns for electronics need a sealed box; a defect report is still "
                              "possible within 7 days"}
    else:
        window, source = RETURN_WINDOW_DAYS[o["country"]], f"refund-{o['country'].lower()}#1"
    eligible = days <= window
    return {**base, "eligible": eligible, "code": "inside_window" if eligible else "outside_window", "days": days,
            "window_days": window, "source": source,
            "reason": f"delivered {days} days ago, {'inside' if eligible else 'outside'} the {window}-day window"}


READ_ONLY_TOOLS = {"get_order_status": get_order_status, "check_refund_eligibility": check_refund_eligibility}
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool")


def call_tool(name, ctx, store=None, session_id=None, **args):
    """Single entry point for every tool call: RBAC, HITL for writes, timeout check, audit log."""
    schema, t0 = TOOL_SCHEMAS[name], time.perf_counter()
    if ctx.role not in schema["roles"]:
        result = {"error": "forbidden"}
    elif not schema["read_only"]:
        req = store.request_approval(session_id, ctx.user_id, name, args)
        result = {"status": "PENDING_APPROVAL", "request_id": req}
    else:
        try:  # hard timeout: the caller stops waiting after TOOL_TIMEOUT_MS
            result = _POOL.submit(READ_ONLY_TOOLS[name], ctx, **args).result(timeout=config.TOOL_TIMEOUT_MS / 1000)
        except ToolTimeout:
            result = {"error": "timeout", "found": False, "order_id": args.get("order_id")}
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if store:
        outcome = (result.get("error") or (result["status"] if name == "request_refund" else None)
                   or ("ok" if result.get("found") else "not_found"))
        store.audit(session_id, ctx.user_id, ctx.role, name, args, outcome, ms)
    return result
