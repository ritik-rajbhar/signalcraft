#!/usr/bin/env python3
"""Write submission.jsonl (30 canonical pairs) — challenge-brief §7.2."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vera import dataset  # noqa: E402
from vera.engine import compose  # noqa: E402

out = Path(__file__).resolve().parent.parent / "submission.jsonl"
with out.open("w", encoding="utf-8") as f:
    for p in dataset.test_pairs():
        r = compose(*dataset.resolve(p["trigger_id"]))
        f.write(json.dumps({"test_id": p["test_id"], "body": r["body"], "cta": r["cta"], "send_as": r["send_as"],
                            "suppression_key": r["suppression_key"], "rationale": r["rationale"]}, ensure_ascii=False) + "\n")
print(f"wrote {out}")
