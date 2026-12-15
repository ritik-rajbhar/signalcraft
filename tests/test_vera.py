"""pytest -q — composer guardrails on all 100 triggers + API contract + replay behaviours."""
import re

import pytest
from fastapi.testclient import TestClient

from vera import dataset
from vera.engine import compose
from vera.server import app, judge

D = dataset.load()
QUALIFYING = ["would you", "do you", "can you tell", "what if", "how about"]


@pytest.mark.parametrize("tid", sorted(D["trigger"]))
def test_compose_every_trigger(tid):
    cat, m, t, c = dataset.resolve(tid)
    r = compose(cat, m, t, c)
    assert r["body"].strip()
    assert r["cta"] and r["send_as"] in ("vera", "merchant_on_behalf") and r["suppression_key"] and r["rationale"]
    ch = r["meta"]["checks"]
    assert ch["ok"], ch
    assert not ch["urls"] and not ch["taboo_hits"]
    assert r == compose(cat, m, t, c), "must be deterministic"
    if r["send_as"] == "merchant_on_behalf":
        assert c is not None


def test_no_hardcoded_facts_leak_across_merchants():
    cat, m, t, c = dataset.resolve("trg_030_research_digest_m_002_bharat_dentist")
    body = compose(cat, m, t, c)["body"]
    assert "Meera" not in body and "124" not in body


@pytest.fixture(scope="module")
def client():
    judge.teardown()
    cl = TestClient(app)
    for scope in ("category", "merchant", "customer"):
        for cid, p in D[scope].items():
            cl.post("/v1/context", json={"scope": scope, "context_id": cid, "version": 1, "payload": p})
    return cl


def test_context_versioning(client):
    p = D["category"]["salons"]
    assert client.post("/v1/context", json={"scope": "category", "context_id": "salons", "version": 1, "payload": p}).json()["accepted"]
    assert client.post("/v1/context", json={"scope": "category", "context_id": "salons", "version": 3, "payload": p}).status_code == 200
    r = client.post("/v1/context", json={"scope": "category", "context_id": "salons", "version": 2, "payload": p})
    assert r.status_code == 409 and r.json()["current_version"] == 3
    assert client.post("/v1/context", json={"scope": "nope", "context_id": "x", "version": 1, "payload": {}}).status_code == 400


def test_tick_and_suppression(client):
    tids = list(D["trigger"])[:25]
    for tid in tids:
        client.post("/v1/context", json={"scope": "trigger", "context_id": tid, "version": 1, "payload": D["trigger"][tid]})
    a1 = client.post("/v1/tick", json={"now": "2026-04-26T10:00:00Z", "available_triggers": tids}).json()["actions"]
    assert 0 < len(a1) <= 20
    a2 = client.post("/v1/tick", json={"now": "2026-04-26T10:05:00Z", "available_triggers": tids}).json()["actions"]
    assert not ({a["trigger_id"] for a in a1} & {a["trigger_id"] for a in a2}), "never resend a trigger"
    assert client.post("/v1/tick", json={"now": "x", "available_triggers": []}).json() == {"actions": []}


def test_auto_reply_across_conversations(client):
    acts = [client.post("/v1/reply", json={"conversation_id": f"c_auto_{i}", "merchant_id": "m_003_studio11_salon_hyderabad",
                                           "from_role": "merchant", "message": "Thank you for contacting us! Our team will respond shortly.",
                                           "turn_number": i}).json()["action"] for i in range(4)]
    assert acts[:3] == ["send", "wait", "end"]


def test_intent_transition(client):
    r = client.post("/v1/reply", json={"conversation_id": "c_int", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant",
                                       "message": "Ok lets do it. Whats next?", "turn_number": 3}).json()
    assert r["action"] == "send" and not any(q in r["body"].lower() for q in QUALIFYING)


@pytest.mark.parametrize("msg", ["Stop messaging me. This is useless spam.", "STOP", "not interested", "band karo ye sab"])
def test_hostile_ends(client, msg):
    r = client.post("/v1/reply", json={"conversation_id": f"c_h_{hash(msg)}", "merchant_id": "m_010_sunrisepharm_pharmacy_lucknow",
                                       "from_role": "merchant", "message": msg, "turn_number": 2}).json()
    assert r["action"] == "end"


def test_hinglish_mirrored(client):
    r = client.post("/v1/reply", json={"conversation_id": "c_hi", "merchant_id": "m_007_powerhouse_gym_bangalore", "from_role": "merchant",
                                       "message": "haan bhai kar do", "turn_number": 2}).json()
    assert r["action"] == "send" and re.search(r"bhejiye|kar dungi|badha", r["body"])


def test_healthz_metadata(client):
    h = client.get("/v1/healthz").json()
    assert h["status"] == "ok" and h["contexts_loaded"]["merchant"] == 50
    m = client.get("/v1/metadata").json()
    assert {"team_name", "model", "approach", "version"} <= set(m)
