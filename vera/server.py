"""HTTP surface.

Judge contract (challenge-testing-brief §2):  /v1/context  /v1/tick  /v1/reply  /v1/healthz  /v1/metadata  (+ /v1/teardown)
Studio UI:                                     /            /ui/api/*   (uses a separate sandbox store — never touches judge state)
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait as fwait
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from . import dataset
from .conversation import ConversationEngine
from .engine import compose, conversation_id_for
from .llm import llm
from .store import SCOPES, Store
from .util import iso_now, parse_dt

VERSION = "1.0.0"
STATIC = Path(__file__).parent / "static"
TICK_BUDGET_S = float(os.getenv("VERA_TICK_BUDGET", "20"))
MAX_ACTIONS = 20
MAX_PER_MERCHANT = 2

judge = Store("judge", snapshot_path=os.getenv("VERA_STATE_FILE") or None)
judge_conv = ConversationEngine(judge)

sandbox = Store("sandbox")
sandbox.load_bulk(dataset.load())
sandbox_conv = ConversationEngine(sandbox)

pool = ThreadPoolExecutor(max_workers=int(os.getenv("VERA_WORKERS", "12")))

app = FastAPI(title="Vera — magicpin merchant engagement engine", version=VERSION)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def metadata_payload() -> dict:
    return {
        "team_name": os.getenv("TEAM_NAME", "Vera"),
        "team_members": [m.strip() for m in os.getenv("TEAM_MEMBERS", "Ritik").split(",") if m.strip()],
        "model": llm.label,
        "approach": ("Deterministic, evidence-grounded composer: trigger-family router (25+ handlers + grounded generic path) "
                     "→ one-signal selection from merchant/category data → single-CTA templates in category voice with Hindi-English code-mix "
                     "→ number-grounding/taboo/URL validator → optional temperature-0 LLM polish that is only accepted if it adds no new facts. "
                     "Stateful reply engine with cross-conversation auto-reply detection, intent→action switching, opt-out suppression."),
        "contact_email": os.getenv("CONTACT_EMAIL", ""),
        "version": VERSION,
        "submitted_at": os.getenv("SUBMITTED_AT", "2026-12-15T00:00:00Z"),
    }


# ================================================================== judge API

@app.get("/v1/healthz")
def healthz():
    return {"status": "ok", "uptime_seconds": int(time.time() - judge.started), "contexts_loaded": judge.counts()}


@app.get("/v1/metadata")
def metadata():
    return metadata_payload()


@app.post("/v1/context")
async def push_context(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"accepted": False, "reason": "invalid_json", "details": "body is not valid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"accepted": False, "reason": "invalid_body", "details": "expected an object"}, status_code=400)
    scope, cid, version, payload = body.get("scope"), body.get("context_id"), body.get("version"), body.get("payload")
    if scope not in SCOPES:
        return JSONResponse({"accepted": False, "reason": "invalid_scope", "details": f"scope must be one of {list(SCOPES)}"}, status_code=400)
    if not cid or not isinstance(cid, str):
        return JSONResponse({"accepted": False, "reason": "invalid_context_id", "details": "context_id required"}, status_code=400)
    if isinstance(version, bool) or not isinstance(version, (int, float)) or int(version) != version:
        return JSONResponse({"accepted": False, "reason": "invalid_version", "details": "version must be an integer"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"accepted": False, "reason": "invalid_payload", "details": "payload must be an object"}, status_code=400)
    status, resp = judge.put_context(scope, cid, int(version), payload)
    return JSONResponse(resp, status_code=status)


def _candidate(store: Store, tid: str, now) -> Optional[dict]:
    t = store.get("trigger", tid)
    if not t:
        return None
    mid = t.get("merchant_id") or (t.get("payload") or {}).get("merchant_id")
    m = store.get("merchant", mid)
    if not m:
        return None
    if tid in store.trigger_sent or store.is_suppressed(t.get("suppression_key")):
        return None
    ms = store.merchant_state.get(mid) or {}
    if ms.get("opted_out") or store.is_suppressed(f"merchant_optout:{mid}"):
        return None
    cat = store.get("category", m.get("category_slug")) or {}
    cid = t.get("customer_id")
    c = store.get("customer", cid) if cid else None
    exp = parse_dt(t.get("expires_at"))
    expired = bool(exp and now and exp < now)
    return {"tid": tid, "t": t, "m": m, "cat": cat, "c": c, "mid": mid, "cid": cid,
            "urgency": t.get("urgency") or 1, "expired": expired}


def plan_tick(store: Store, conv: ConversationEngine, now_s: Optional[str], available: List[str]) -> List[dict]:
    started = time.time()
    now = parse_dt(now_s)
    seen, cands = set(), []
    for tid in available or []:
        if tid in seen:
            continue
        seen.add(tid)
        c = _candidate(store, tid, now)
        if c:
            cands.append(c)
    # Most urgent first; expired triggers (if the judge still lists them) go last.
    cands.sort(key=lambda c: (c["expired"], -int(c["urgency"]), c["tid"]))

    chosen, per_merchant, per_customer = [], {}, set()
    for c in cands:
        if c["cid"] and c["c"] is not None:
            if c["cid"] in per_customer:
                continue
            per_customer.add(c["cid"])
        else:
            if per_merchant.get(c["mid"], 0) >= MAX_PER_MERCHANT:
                continue
            per_merchant[c["mid"]] = per_merchant.get(c["mid"], 0) + 1
        chosen.append(c)
        if len(chosen) >= MAX_ACTIONS:
            break

    futures = {pool.submit(compose, c["cat"], c["m"], c["t"], c["c"], now_s): c for c in chosen}
    remaining = max(1.0, TICK_BUDGET_S - (time.time() - started))
    done, not_done = fwait(futures, timeout=remaining)
    actions = []
    for fut, c in futures.items():
        try:
            res = fut.result() if fut in done else compose(c["cat"], c["m"], c["t"], c["c"], now_s, polish=False)
        except Exception as e:
            store.stats["errors"] += 1
            store.log("error", f"compose failed for {c['tid']}: {e}")
            continue
        cid = c["cid"] if res["send_as"] != "vera" else None
        conv_id = conversation_id_for(c["t"], c["mid"], cid)
        while conv_id in store.conversations:
            conv_id += "_2"
        action = {
            "conversation_id": conv_id, "merchant_id": c["mid"], "customer_id": cid,
            "send_as": res["send_as"], "trigger_id": c["tid"],
            "template_name": res["template_name"], "template_params": res["template_params"],
            "body": res["body"], "cta": res["cta"], "suppression_key": res["suppression_key"],
            "rationale": res["rationale"] + (" (Trigger is past its expires_at but was listed as active by the judge.)" if c["expired"] else ""),
        }
        actions.append((c, action, res))
    out = []
    for c, action, res in sorted(actions, key=lambda x: (x[0]["expired"], -int(x[0]["urgency"]))):
        store.trigger_sent[c["tid"]] = action["conversation_id"]
        store.suppress(action["suppression_key"])
        conv.open(action["conversation_id"], c["mid"], action["customer_id"], c["tid"], c["t"].get("kind", ""),
                  action["body"], action["send_as"], action["cta"])
        store.stats["actions_sent"] += 1
        store.log("send", f"{action['send_as']} → {action['customer_id'] or c['mid']} [{c['t'].get('kind')}]",
                  {"conversation_id": action["conversation_id"], "body": action["body"], "handler": res["meta"]["handler"]})
        out.append(action)
    return out


@app.post("/v1/tick")
async def tick(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    judge.stats["ticks"] += 1
    available = body.get("available_triggers") or []
    if not isinstance(available, list):
        available = []
    import asyncio
    try:
        actions = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, plan_tick, judge, judge_conv, body.get("now"), [str(a) for a in available]),
            timeout=TICK_BUDGET_S + 5)
    except Exception as e:
        judge.stats["errors"] += 1
        judge.log("error", f"tick failed: {e}")
        actions = []
    judge.log("tick", f"now={body.get('now')} available={len(available)} → {len(actions)} action(s)")
    return {"actions": actions}


@app.post("/v1/reply")
async def reply(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"action": "wait", "wait_seconds": 600, "rationale": "Malformed reply payload."})
    judge.stats["replies"] += 1
    import asyncio
    try:
        out = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, judge_conv.reply, body), timeout=25)
    except Exception as e:
        judge.stats["errors"] += 1
        judge.log("error", f"reply failed: {e}")
        out = {"action": "wait", "wait_seconds": 1800, "rationale": "Internal hiccup; backing off rather than sending something wrong."}
    judge.log("reply", f"{body.get('from_role', 'merchant')} {body.get('conversation_id')}: \"{str(body.get('message'))[:80]}\" → {out['action']}",
              {"in": body.get("message"), "out": out})
    return out


@app.post("/v1/teardown")
def teardown():
    judge.teardown()
    return {"ok": True, "wiped_at": iso_now()}


# =================================================================== studio UI

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/ui/api/overview")
def ui_overview():
    return {
        "metadata": metadata_payload(), "llm": {"enabled": llm.enabled, "label": llm.label, "calls": llm.calls, "failures": llm.failures},
        "judge": {"contexts": judge.counts(), "stats": judge.stats, "conversations": len(judge.conversations),
                  "uptime_seconds": int(time.time() - judge.started)},
        "sandbox": {"contexts": sandbox.counts()},
    }


@app.get("/ui/api/catalog")
def ui_catalog():
    d = dataset.load()
    trig = []
    for tid, t in d["trigger"].items():
        m = d["merchant"].get(t.get("merchant_id")) or {}
        c = d["customer"].get(t.get("customer_id")) if t.get("customer_id") else None
        trig.append({"id": tid, "kind": t.get("kind"), "scope": t.get("scope"), "urgency": t.get("urgency"),
                     "merchant_id": t.get("merchant_id"), "merchant": (m.get("identity") or {}).get("name"),
                     "category": m.get("category_slug"), "city": (m.get("identity") or {}).get("city"),
                     "customer": ((c or {}).get("identity") or {}).get("name"), "placeholder": bool((t.get("payload") or {}).get("placeholder"))})
    return {"triggers": trig, "test_pairs": dataset.test_pairs(), "categories": list(d["category"].keys())}


@app.get("/ui/api/context/{scope}/{cid}")
def ui_context(scope: str, cid: str):
    return dataset.load().get(scope, {}).get(cid) or JSONResponse({"error": "not found"}, status_code=404)


@app.post("/ui/api/compose")
def ui_compose(body: Dict[str, Any] = Body(...)):
    t0 = time.time()
    if body.get("custom"):
        cu = body["custom"]
        res = compose(cu.get("category"), cu.get("merchant"), cu.get("trigger"), cu.get("customer"), body.get("now"))
        ctxs = cu
    else:
        r = dataset.resolve(body.get("trigger_id", ""))
        if not r:
            return JSONResponse({"error": "unknown trigger"}, status_code=404)
        cat, m, t, c = r
        res = compose(cat, m, t, c, body.get("now"))
        ctxs = {"category": cat, "merchant": m, "trigger": t, "customer": c}
    res["latency_ms"] = round((time.time() - t0) * 1000, 1)
    res["contexts"] = ctxs
    return res


@app.post("/ui/api/run-tests")
def ui_run_tests():
    out = []
    for p in dataset.test_pairs():
        r = dataset.resolve(p["trigger_id"])
        if not r:
            continue
        t0 = time.time()
        res = compose(*r)
        out.append({**p, "kind": r[2].get("kind"), "merchant": (r[1].get("identity") or {}).get("name"),
                    "category": r[1].get("category_slug"), "result": res, "latency_ms": round((time.time() - t0) * 1000, 1)})
    return {"results": out}


@app.get("/ui/api/submission.jsonl")
def ui_submission():
    lines = []
    for p in dataset.test_pairs():
        r = dataset.resolve(p["trigger_id"])
        if not r:
            continue
        res = compose(*r)
        lines.append(json.dumps({"test_id": p["test_id"], "body": res["body"], "cta": res["cta"], "send_as": res["send_as"],
                                 "suppression_key": res["suppression_key"], "rationale": res["rationale"]}, ensure_ascii=False))
    return PlainTextResponse("\n".join(lines) + "\n", media_type="application/x-ndjson",
                             headers={"Content-Disposition": "attachment; filename=submission.jsonl"})


@app.post("/ui/api/chat/start")
def ui_chat_start(body: Dict[str, Any] = Body(...)):
    r = dataset.resolve(body.get("trigger_id", ""))
    if not r:
        return JSONResponse({"error": "unknown trigger"}, status_code=404)
    cat, m, t, c = r
    res = compose(cat, m, t, c)
    conv_id = f"sb_{int(time.time() * 1000)}"
    cust = c.get("customer_id") if c and res["send_as"] != "vera" else None
    sandbox_conv.open(conv_id, m["merchant_id"], cust, t["id"], t.get("kind", ""), res["body"], res["send_as"], res["cta"])
    sandbox.mstate(m["merchant_id"]).update({"auto_texts": {}, "auto_count": 0, "opted_out": False})
    return {"conversation_id": conv_id, "opening": res, "role": "customer" if cust else "merchant"}


@app.post("/ui/api/chat/reply")
def ui_chat_reply(body: Dict[str, Any] = Body(...)):
    conv = sandbox.conversations.get(body.get("conversation_id"))
    if not conv:
        return JSONResponse({"error": "unknown conversation"}, status_code=404)
    turn = sum(1 for t in conv["turns"] if t["from"] != "bot") + 2
    req = {"conversation_id": body["conversation_id"], "merchant_id": conv["merchant_id"], "customer_id": conv.get("customer_id"),
           "from_role": body.get("role") or ("customer" if conv.get("customer_id") else "merchant"),
           "message": body.get("message", ""), "received_at": iso_now(), "turn_number": turn}
    t0 = time.time()
    out = sandbox_conv.reply(req)
    out["latency_ms"] = round((time.time() - t0) * 1000, 1)
    return out


@app.get("/ui/api/events")
def ui_events(limit: int = 120):
    return {"events": list(judge.events)[:limit], "stats": judge.stats, "contexts": judge.counts()}


@app.get("/ui/api/judge/conversations")
def ui_judge_conversations():
    return {"conversations": [{"id": k, **{kk: v[kk] for kk in ("merchant_id", "customer_id", "kind", "status", "stage", "turns")}}
                              for k, v in list(judge.conversations.items())[-60:]]}
