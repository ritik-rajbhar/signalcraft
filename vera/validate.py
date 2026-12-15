"""Output guards: every number traceable, no taboo words, no URLs, one CTA."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Set

NUM_RE = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")
URL_RE = re.compile(r"(https?://|www\.)\S+", re.I)


def _norm_num(tok: str) -> str:
    t = tok.replace(",", "")
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    return t


def allowed_numbers(*objs: Any, extra: Iterable[str] = ()) -> Set[str]:
    out: Set[str] = set()

    def walk(o: Any):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(k)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, bool) or o is None:
            return
        elif isinstance(o, (int, float)):
            out.add(_norm_num(str(o)))
            if isinstance(o, float) and abs(o) <= 1.5:
                for val in (round(o * 100), round(o * 100, 1), round(abs(o) * 100), round(abs(o) * 100, 1)):
                    out.add(_norm_num(str(val)))
            if abs(o) >= 1:
                out.add(_norm_num(str(abs(o))))
        elif isinstance(o, str):
            for tok in NUM_RE.findall(o):
                out.add(_norm_num(tok))
                # dates like 2026-04-28 also yield their day without zero padding
                out.add(_norm_num(tok.lstrip("0") or "0"))
    for o in objs:
        walk(o)
    for e in extra:
        for tok in NUM_RE.findall(str(e)):
            out.add(_norm_num(tok))
    return out


def check(body: str, allowed: Set[str], taboos: List[str]) -> Dict[str, Any]:
    nums = [_norm_num(t) for t in NUM_RE.findall(body)]
    # Small integers (step counts, "2 minutes", "1/2" replies) are structural, not claims.
    ungrounded = sorted({n for n in nums if n not in allowed and not (n.isdigit() and int(n) <= 12)})
    low = body.lower()
    taboo_hits = []
    for t in taboos:
        phrase = re.sub(r"\(.*?\)", "", t).strip().lower()
        if phrase and phrase in low:
            taboo_hits.append(phrase)
    urls = URL_RE.findall(body)
    reply_asks = len(re.findall(r"\breply\b|\bbas yes\b|\bek yes\b", low))
    last = re.split(r"(?<=[.!?])\s+", body.strip())[-1] if body.strip() else ""
    cta_last = bool(re.search(r"\?|reply|yes|confirm|bata|tell me|just say", last, re.I))
    return {
        "numbers_total": len(nums),
        "numbers_ungrounded": ungrounded,
        "grounded": not ungrounded,
        "taboo_hits": taboo_hits,
        "urls": urls,
        "single_cta": reply_asks <= 2,
        "cta_in_last_sentence": cta_last,
        "length": len(body),
        "ok": not taboo_hits and not urls and reply_asks <= 2 and bool(body.strip()),
    }


def dumps_ctx(*objs: Any) -> str:
    return json.dumps(objs, ensure_ascii=False, default=str)
