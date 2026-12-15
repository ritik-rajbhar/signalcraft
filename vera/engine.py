"""compose() — the public composition contract from the challenge brief (§5)."""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

from .composer import Draft, build_draft, tidy
from .context import Ctx
from .llm import llm
from .util import humanize, slug_short
from .validate import allowed_numbers, check

USE_LLM = os.getenv("VERA_LLM_POLISH", "1") != "0"


def _suppression_key(ctx: Ctx) -> str:
    sk = ctx.t.get("suppression_key")
    if sk:
        return sk
    week = ctx.ref_date.strftime("%G-W%V") if ctx.ref_date else "na"
    who = (ctx.c or {}).get("customer_id") or ctx.m.get("merchant_id", "")
    return f"{ctx.kind}:{who}:{week}"


def compose(category: Optional[dict], merchant: Optional[dict], trigger: Optional[dict],
            customer: Optional[dict] = None, now: Any = None, polish: Optional[bool] = None) -> Dict[str, Any]:
    ctx = Ctx(category, merchant, trigger, customer, now)
    d: Draft = build_draft(ctx)
    body = tidy(d.body)

    allowed = allowed_numbers(category, merchant, trigger, customer)
    det_checks = check(body, allowed | allowed_numbers(extra=d.facts), ctx.taboos)
    source = "deterministic"

    do_polish = (USE_LLM if polish is None else polish) and llm.enabled
    if do_polish:
        out = llm.polish(body, [f for f in d.facts if f], ctx.slug, "customer" if d.send_as != "vera" else "merchant")
        if out:
            # LLM may only reuse numbers already present in the draft or the contexts.
            pc = check(out, allowed | allowed_numbers(extra=[body]), ctx.taboos)
            if pc["grounded"] and pc["ok"] and len(out) <= len(body) * 1.25 and pc["cta_in_last_sentence"]:
                body, det_checks, source = tidy(out), pc, f"llm:{llm.model}"

    kind = ctx.kind
    template = f"{'merchant' if d.send_as != 'vera' else 'vera'}_{kind}_v1"
    rationale = d.rationale
    if d.levers:
        rationale += f" Levers: {', '.join(d.levers)}."
    return {
        "body": body,
        "cta": d.cta,
        "send_as": d.send_as,
        "suppression_key": _suppression_key(ctx),
        "rationale": rationale,
        "template_name": template,
        "template_params": [p for p in d.params if p],
        "meta": {
            "handler": d.handler,
            "trigger_kind": kind,
            "facts": [f for f in d.facts if f],
            "levers": d.levers,
            "checks": det_checks,
            "language": ("hinglish" if (ctx.hi if d.send_as == "vera" else ctx.cust_lang == "hinglish") else "en"),
            "source": source,
            "merchant": ctx.mname,
            "category": ctx.slug,
        },
    }


def conversation_id_for(trigger: dict, merchant_id: str, customer_id: Optional[str]) -> str:
    kind = (trigger or {}).get("kind", "msg")
    who = customer_id.split("_for_")[0] if customer_id else slug_short(merchant_id)
    tid = (trigger or {}).get("id", "")
    suffix = tid.split("_")[1] if tid.count("_") >= 1 else tid[-6:]
    return f"conv_{who}_{kind}_{suffix}"


__all__ = ["compose", "conversation_id_for", "humanize"]
