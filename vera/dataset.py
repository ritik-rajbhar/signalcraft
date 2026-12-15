"""Loader for the bundled challenge dataset (used by the UI sandbox, tests and submission script)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parent.parent / "dataset"


def _load_dir(p: Path, key: str) -> Dict[str, dict]:
    out = {}
    if p.exists():
        for f in sorted(p.glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            out[d.get(key) or f.stem] = d
    return out


@lru_cache(maxsize=1)
def load() -> Dict[str, Dict[str, dict]]:
    exp = ROOT / "expanded"
    if (exp / "merchants").exists():
        data = {
            "category": _load_dir(exp / "categories", "slug"),
            "merchant": _load_dir(exp / "merchants", "merchant_id"),
            "customer": _load_dir(exp / "customers", "customer_id"),
            "trigger": _load_dir(exp / "triggers", "id"),
        }
    else:
        data = {"category": _load_dir(ROOT / "categories", "slug"), "merchant": {}, "customer": {}, "trigger": {}}
        for name, scope, key in (("merchants_seed.json", "merchant", "merchant_id"),
                                 ("customers_seed.json", "customer", "customer_id"),
                                 ("triggers_seed.json", "trigger", "id")):
            f = ROOT / name
            if f.exists():
                raw = json.loads(f.read_text(encoding="utf-8"))
                for item in raw.get(scope + "s", []):
                    data[scope][item[key]] = item
    return data


def test_pairs() -> list:
    f = ROOT / "expanded" / "test_pairs.json"
    return json.loads(f.read_text(encoding="utf-8"))["pairs"] if f.exists() else []


def resolve(trigger_id: str, data=None):
    data = data or load()
    t = data["trigger"].get(trigger_id)
    if not t:
        return None
    m = data["merchant"].get(t.get("merchant_id"))
    cat = data["category"].get((m or {}).get("category_slug"))
    c = data["customer"].get(t.get("customer_id")) if t.get("customer_id") else None
    return cat, m, t, c
