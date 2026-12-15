"""Challenge-brief §7 interface: compose() and respond() as plain functions.

    from bot import compose
    compose(category, merchant, trigger, customer) -> {body, cta, send_as, suppression_key, rationale}
"""
from __future__ import annotations

from typing import Optional

from vera.conversation import ConversationEngine
from vera.engine import compose as _compose
from vera.store import Store

_store = Store("bot_py")
_engine = ConversationEngine(_store)


def compose(category: dict, merchant: dict, trigger: dict, customer: Optional[dict] = None) -> dict:
    r = _compose(category, merchant, trigger, customer)
    return {k: r[k] for k in ("body", "cta", "send_as", "suppression_key", "rationale")}


def respond(state: dict, merchant_message: str) -> dict:
    """state: {conversation_id, merchant_id, customer_id?, category?, merchant?, trigger?, customer?, from_role?}"""
    for scope in ("category", "merchant", "trigger", "customer"):
        obj = state.get(scope)
        if obj:
            cid = obj.get("slug") or obj.get("merchant_id") or obj.get("id") or obj.get("customer_id")
            _store.put_context(scope, cid, 1, obj)
    conv_id = state.get("conversation_id") or "conv_local"
    if conv_id not in _store.conversations and state.get("trigger"):
        t = state["trigger"]
        _engine.open(conv_id, state.get("merchant_id") or t.get("merchant_id"), state.get("customer_id"), t.get("id"),
                     t.get("kind", ""), state.get("last_bot_body", ""), "vera", "binary_yes_no")
    return _engine.reply({"conversation_id": conv_id, "merchant_id": state.get("merchant_id"),
                          "customer_id": state.get("customer_id"), "from_role": state.get("from_role", "merchant"),
                          "message": merchant_message})
