#!/usr/bin/env python3
"""Offline judge harness — mirrors challenge-testing-brief §4 against a running bot.

    python scripts/local_judge.py                 # BOT_URL defaults to http://localhost:8080
    BOT_URL=https://your-bot.onrender.com python scripts/local_judge.py

Phases: warmup (255 contexts) → test window (5-min ticks with trigger pushes) → adaptive injection
(new digest version, perf shift, unseen trigger kind, surprise customer + recall) → replays
(auto-reply hell, intent transition, hostile, curveball) → schema + timing report.
No LLM key needed; this checks the contract and behaviours, not subjective quality.
"""
from __future__ import annotations

import copy
import json
import os
import sys
import time
from pathlib import Path
from urllib import request as rq, error as er

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from vera import dataset  # noqa: E402

BOT = os.getenv("BOT_URL", "http://127.0.0.1:8080").rstrip("/")
REQUIRED = ["conversation_id", "merchant_id", "send_as", "trigger_id", "body", "cta", "suppression_key", "rationale"]
fails, warns, timings = [], [], []


def call(method, path, body=None, timeout=30):
    t0 = time.time()
    req = rq.Request(BOT + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                     headers={"Content-Type": "application/json"})
    try:
        with rq.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read().decode())
            code = r.status
    except er.HTTPError as e:
        out, code = json.loads(e.read().decode() or "{}"), e.code
    dt = (time.time() - t0) * 1000
    timings.append((path, dt))
    return code, out, dt


def ok(cond, msg):
    print(("  \033[92mPASS\033[0m " if cond else "  \033[91mFAIL\033[0m ") + msg)
    if not cond:
        fails.append(msg)


def push(scope, cid, payload, v=1):
    return call("POST", "/v1/context", {"scope": scope, "context_id": cid, "version": v, "payload": payload,
                                        "delivered_at": "2026-04-26T10:00:00Z"})


def main():
    d = dataset.load()
    print(f"\n== Bot: {BOT}")
    call("POST", "/v1/teardown", {})

    print("\n== Phase 1 · warmup")
    c, h, dt = call("GET", "/v1/healthz")
    ok(c == 200 and h.get("status") == "ok", f"healthz ({dt:.0f} ms)")
    c, m, _ = call("GET", "/v1/metadata")
    ok(c == 200 and all(k in m for k in ("team_name", "model", "approach", "version")), f"metadata: {m.get('team_name')} / {m.get('model')}")
    for scope in ("category", "merchant", "customer"):
        bad = [cid for cid, p in d[scope].items() if not push(scope, cid, p)[1].get("accepted")]
        ok(not bad, f"{len(d[scope])} {scope} contexts accepted")
    c, h, _ = call("GET", "/v1/healthz")
    ok(h["contexts_loaded"] == {"category": 5, "merchant": 50, "customer": 200, "trigger": 0}, f"contexts_loaded={h['contexts_loaded']}")
    c, r, _ = push("category", "dentists", d["category"]["dentists"], 1)
    ok(c == 200 and r.get("accepted"), "same-version re-push is an idempotent no-op")
    c, r, _ = push("category", "dentists", {"slug": "dentists"}, 0)
    ok(c == 409 and r.get("reason") == "stale_version", "lower version → 409 stale_version")
    c, r, _ = call("POST", "/v1/context", {"scope": "bogus", "context_id": "x", "version": 1, "payload": {}})
    ok(c == 400, "invalid scope → 400")

    print("\n== Phase 2 · test window (12 ticks × 5 simulated minutes)")
    pairs = dataset.test_pairs()
    tids = [p["trigger_id"] for p in pairs]
    all_actions, bodies = [], set()
    for i in range(12):
        batch = tids[i * 3:(i + 1) * 3] if i < 10 else []
        for tid in batch:
            push("trigger", tid, d["trigger"][tid])
        now = f"2026-04-26T{10 + (i * 5) // 60:02d}:{(i * 5) % 60:02d}:00Z"
        active = tids[: (i + 1) * 3]
        c, r, dt = call("POST", "/v1/tick", {"now": now, "available_triggers": active})
        acts = r.get("actions", [])
        ok(c == 200 and dt < 30000 and len(acts) <= 20, f"tick {i + 1:02d}: {len(acts)} action(s) in {dt:.0f} ms")
        for a in acts:
            missing = [k for k in REQUIRED if not a.get(k)]
            if missing:
                fails.append(f"action {a.get('trigger_id')} missing {missing}")
            if a["body"] in bodies:
                fails.append(f"duplicate body for {a['trigger_id']}")
            bodies.add(a["body"])
            if "http" in a["body"]:
                fails.append(f"URL in body {a['trigger_id']}")
            all_actions.append(a)
    sent = {a["trigger_id"] for a in all_actions}
    ok(len(sent) == len(set(tids)), f"all {len(set(tids))} canonical triggers sent exactly once (got {len(sent)}, {len(all_actions)} actions)")
    cust = [a for a in all_actions if a["send_as"] == "merchant_on_behalf"]
    ok(all(a["customer_id"] for a in cust), f"{len(cust)} customer-facing sends carry customer_id")

    print("\n== Phase 3 · adaptive injection")
    cat = copy.deepcopy(d["category"]["dentists"])
    cat["digest"].insert(0, {"id": "d_NEW_inject", "kind": "research", "title": "Silver diamine fluoride arrests 81% of early caries in 12 months",
                             "source": "Indian J Dent Res, Jan 2027", "trial_n": 640, "patient_segment": "high_risk_adults",
                             "summary": "Single annual SDF application arrested 81% of early lesions vs 44% control."})
    push("category", "dentists", cat, 2)
    merch = copy.deepcopy(d["merchant"]["m_001_drmeera_dentist_delhi"])
    merch["performance"].update({"views": 3120, "calls": 9, "delta_7d": {"views_pct": 0.05, "calls_pct": -0.42}})
    push("merchant", merch["merchant_id"], merch, 2)
    new_trg = [
        {"id": "trg_inj_research", "scope": "merchant", "kind": "research_digest", "source": "external", "merchant_id": merch["merchant_id"],
         "payload": {"category": "dentists", "top_item_id": "d_NEW_inject"}, "urgency": 2, "suppression_key": "research:dentists:inject",
         "expires_at": "2027-05-03T00:00:00Z"},
        {"id": "trg_inj_dip", "scope": "merchant", "kind": "perf_dip", "source": "internal", "merchant_id": merch["merchant_id"],
         "payload": {"metric": "calls", "delta_pct": -0.42, "window": "7d"}, "urgency": 4, "suppression_key": "perf_dip:m001:inject",
         "expires_at": "2027-05-03T00:00:00Z"},
        {"id": "trg_inj_unknown", "scope": "merchant", "kind": "local_news_event", "source": "external", "merchant_id": "m_005_pizzajunction_restaurant_delhi",
         "payload": {"headline": "Metro Blue Line closed near Sant Nagar 6-10pm Saturday", "impact": "footfall"}, "urgency": 3,
         "suppression_key": "news:m005:inject", "expires_at": "2027-05-03T00:00:00Z"},
    ]
    new_c = {"customer_id": "c_inj_neha", "merchant_id": "m_001_drmeera_dentist_delhi",
             "identity": {"name": "Neha", "language_pref": "english"}, "relationship": {"last_visit": "2026-06-02", "visits_total": 3},
             "state": "lapsed_soft", "preferences": {"preferred_slots": "saturday_morning", "reminder_opt_in": True},
             "consent": {"opted_in_at": "2026-01-10", "scope": ["recall_reminders"]}}
    push("customer", new_c["customer_id"], new_c)
    new_trg.append({"id": "trg_inj_recall", "scope": "customer", "kind": "recall_due", "source": "internal", "merchant_id": "m_001_drmeera_dentist_delhi",
                    "customer_id": "c_inj_neha", "payload": {"service_due": "6_month_cleaning", "due_date": "2026-12-02",
                                                             "available_slots": [{"label": "Sat 20 Dec, 10am"}, {"label": "Sat 20 Dec, 11:30am"}]},
                    "urgency": 3, "suppression_key": "recall:c_inj_neha", "expires_at": "2027-01-30T00:00:00Z"})
    for t in new_trg:
        push("trigger", t["id"], t)
    c, r, dt = call("POST", "/v1/tick", {"now": "2026-04-26T11:05:00Z", "available_triggers": [t["id"] for t in new_trg]})
    by = {a["trigger_id"]: a for a in r.get("actions", [])}
    ok("Silver diamine" in by.get("trg_inj_research", {}).get("body", ""), "new digest version used in next research send")
    ok("42%" in by.get("trg_inj_dip", {}).get("body", ""), "shifted performance numbers used in perf_dip send")
    ok("Metro Blue Line" in by.get("trg_inj_unknown", {}).get("body", ""), "unseen trigger kind handled from payload facts")
    rc = by.get("trg_inj_recall", {})
    ok(rc.get("send_as") == "merchant_on_behalf" and "Sat 20 Dec" in rc.get("body", ""), "surprise customer + recall → customer-facing with real slots")
    for a in r.get("actions", []):
        print(f"     · [{a['trigger_id']}] {a['body'][:150]}…")

    print("\n== Phase 4 · replays")
    mid = "m_001_drmeera_dentist_delhi"
    acts = []
    for i in range(1, 5):
        _, a, _ = call("POST", "/v1/reply", {"conversation_id": f"conv_auto_{i}", "merchant_id": mid, "from_role": "merchant",
                                              "message": "Thank you for contacting us! Our team will respond shortly.", "turn_number": i + 1})
        acts.append(a["action"])
    ok("end" in acts and acts.index("end") <= 2, f"auto-reply hell → {acts}")
    conv = next((a["conversation_id"] for a in all_actions if a["merchant_id"] == "m_003_studio11_salon_hyderabad"), "conv_x")
    _, a1, _ = call("POST", "/v1/reply", {"conversation_id": conv, "merchant_id": "m_003_studio11_salon_hyderabad", "from_role": "merchant",
                                          "message": "Hmm interesting, tell me more", "turn_number": 2})
    _, a2, _ = call("POST", "/v1/reply", {"conversation_id": conv, "merchant_id": "m_003_studio11_salon_hyderabad", "from_role": "merchant",
                                          "message": "Ok lets do it. Whats next?", "turn_number": 3})
    low = a2.get("body", "").lower()
    ok(a2["action"] == "send" and not any(q in low for q in ["would you", "do you", "can you tell", "what if", "how about"])
       and any(w in low for w in ["done", "sending", "draft", "here", "confirm", "proceed", "next"]), "intent transition → action mode, no re-qualifying")
    print(f"     · {a2.get('body', '')[:160]}…")
    _, a, _ = call("POST", "/v1/reply", {"conversation_id": "conv_hostile", "merchant_id": "m_002_bharat_dentist_mumbai", "from_role": "merchant",
                                         "message": "Why are you bothering me. This is useless. Stop sending these.", "turn_number": 2})
    ok(a["action"] == "end", "hostile → end")
    _, a, _ = call("POST", "/v1/reply", {"conversation_id": "conv_cb", "merchant_id": "m_006_southindiancafe_restaurant_bangalore", "from_role": "merchant",
                                         "message": "Btw can you also help me with my GST filing this month?", "turn_number": 2})
    ok(a["action"] == "send" and "CA" in a.get("body", ""), "off-topic GST → polite decline + redirect")
    c, r, _ = call("POST", "/v1/tick", {"now": "2026-04-26T11:10:00Z", "available_triggers": ["trg_005_renewal_due_bharat", "trg_004_perf_dip_bharat"]})
    ok(not any(x["merchant_id"] == "m_002_bharat_dentist_mumbai" for x in r.get("actions", [])), "opted-out merchant gets no further proactive sends")

    print("\n== Report")
    slow = max(t for _, t in timings)
    print(f"  calls={len(timings)}  max latency={slow:.0f} ms  avg={sum(t for _, t in timings) / len(timings):.0f} ms")
    print(f"  {'ALL CHECKS PASSED' if not fails else f'{len(fails)} FAILURE(S):'}")
    for f in fails:
        print("   -", f)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
