"""Read-only views over the four raw context dicts.

Everything the composer says must come out of here — this layer derives facts
(peer gaps, worst metric, matching offers, seasonal beat) but never invents them.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .util import (
    HINDI_BELT, REGIONAL_GREETING, humanize, parse_dt, to_num,
)

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]

PLACE_WORD = {
    "dentists": "clinic", "salons": "salon", "restaurants": "restaurant",
    "gyms": "studio", "pharmacies": "pharmacy",
}
AUDIENCE_WORD = {
    "dentists": "patients", "salons": "clients", "restaurants": "diners",
    "gyms": "members", "pharmacies": "customers",
}


def month_set(month_range: str) -> List[int]:
    """'Nov-Feb' -> [11,12,1,2]; 'Jan' -> [1]; 'Feb 14' -> [2]."""
    found = [MONTHS.index(m) + 1 for m in re.findall(r"[a-z]{3}", (month_range or "").lower()) if m in MONTHS]
    if not found:
        return []
    if len(found) == 1:
        return found
    a, b = found[0], found[-1]
    out, cur = [], a
    while True:
        out.append(cur)
        if cur == b or len(out) > 12:
            break
        cur = cur % 12 + 1
    return out


class Ctx:
    def __init__(self, category: Optional[dict], merchant: Optional[dict], trigger: Optional[dict],
                 customer: Optional[dict] = None, now: Any = None):
        self.cat: dict = category or {}
        self.m: dict = merchant or {}
        self.t: dict = trigger or {}
        self.c: Optional[dict] = customer or None

        self.slug: str = (self.m.get("category_slug") or self.cat.get("slug") or "").lower()
        ident = self.m.get("identity") or {}
        self.ident = ident
        self.mname: str = ident.get("name") or "your business"
        self.locality: str = ident.get("locality") or ""
        self.city: str = ident.get("city") or ""
        self.owner: str = (ident.get("owner_first_name") or "").strip()
        self.langs: List[str] = [str(x).lower() for x in (ident.get("languages") or [])]
        self.hi: bool = "hi" in self.langs and self.city.lower() in HINDI_BELT
        self.verified = ident.get("verified")

        self.perf: dict = self.m.get("performance") or {}
        self.delta: dict = self.perf.get("delta_7d") or {}
        self.peer: dict = self.cat.get("peer_stats") or {}
        self.agg: dict = self.m.get("customer_aggregate") or {}
        self.sub: dict = self.m.get("subscription") or {}
        self.payload: dict = self.t.get("payload") or {}
        self.kind: str = (self.t.get("kind") or "generic").lower()
        self.urgency = self.t.get("urgency")
        self.voice: dict = self.cat.get("voice") or {}
        self.taboos: List[str] = list(self.voice.get("vocab_taboo") or self.voice.get("taboos") or [])
        self.reviews: List[dict] = self.m.get("review_themes") or []
        self.history: List[dict] = self.m.get("conversation_history") or []
        self.signals: Dict[str, Optional[str]] = {}
        for s in self.m.get("signals") or []:
            k, _, v = str(s).partition(":")
            self.signals[k.strip()] = v.strip() or None

        offers = self.m.get("offers") or []
        self.offers_active: List[str] = [o.get("title") for o in offers if o.get("title") and (o.get("status") or "active") == "active"]
        self.offers_inactive: List[str] = [o.get("title") for o in offers if o.get("title") and o.get("status") not in (None, "active")]
        self.catalog: List[dict] = self.cat.get("offer_catalog") or []

        self.now: Optional[datetime] = parse_dt(now) if isinstance(now, str) else now
        self.ref_date: Optional[datetime] = self.now or self._infer_ref_date()

    # ------------------------------------------------------------------ identity
    def _infer_ref_date(self) -> Optional[datetime]:
        stamps = [parse_dt(h.get("ts")) for h in self.history]
        stamps = [s for s in stamps if s]
        return max(stamps) if stamps else None

    @property
    def owner_clean(self) -> str:
        return re.sub(r"^dr\.?\s*", "", self.owner, flags=re.I).strip()

    @property
    def salutation(self) -> str:
        if self.slug == "dentists" and self.owner_clean:
            return f"Dr. {self.owner_clean}"
        if self.owner_clean:
            return f"{self.owner_clean} ji" if self.hi else self.owner_clean
        return f"{self.mname} team"

    @property
    def opener(self) -> str:
        if self.slug == "dentists" and self.owner_clean:
            return f"Dr. {self.owner_clean},"
        if self.owner_clean:
            return f"Namaste {self.owner_clean} ji," if self.hi else f"Hi {self.owner_clean},"
        return f"Hi {self.mname} team,"

    @property
    def place(self) -> str:
        return PLACE_WORD.get(self.slug, "business")

    @property
    def audience(self) -> str:
        return AUDIENCE_WORD.get(self.slug, "customers")

    @property
    def brand_for_customer(self) -> str:
        """How the merchant signs a customer-facing message."""
        if self.slug == "dentists" and self.owner_clean:
            return f"Dr. {self.owner_clean}'s clinic"
        return self.mname

    @property
    def signer(self) -> str:
        if self.owner_clean and self.slug != "dentists":
            return f"{self.owner_clean} from {self.mname}"
        return self.brand_for_customer

    # --------------------------------------------------------------- performance
    def metric(self, name: str) -> Optional[float]:
        return to_num(self.perf.get(name))

    def ctr_gap(self) -> Optional[Tuple[float, float]]:
        ctr, peer = to_num(self.perf.get("ctr")), to_num(self.peer.get("avg_ctr"))
        if ctr is None or peer is None or peer == 0:
            return None
        return ctr, peer

    def worst_delta(self) -> Optional[Tuple[str, float]]:
        items = [(k.replace("_pct", ""), to_num(v)) for k, v in self.delta.items() if to_num(v) is not None]
        items = [i for i in items if i[1] < 0]
        return min(items, key=lambda x: x[1]) if items else None

    def best_delta(self) -> Optional[Tuple[str, float]]:
        items = [(k.replace("_pct", ""), to_num(v)) for k, v in self.delta.items() if to_num(v) is not None]
        items = [i for i in items if i[1] > 0]
        return max(items, key=lambda x: x[1]) if items else None

    # -------------------------------------------------------------------- offers
    def find_offer(self, *keywords: str) -> Optional[str]:
        kws = [k.lower() for k in keywords if k]
        for title in self.offers_active:
            if any(k in title.lower() for k in kws):
                return title
        return None

    def catalog_offer(self, *keywords: str, prefer_price: bool = True) -> Optional[str]:
        kws = [k.lower() for k in keywords if k]
        pool = self.catalog
        if kws:
            hits = [o for o in pool if any(k in (o.get("title") or "").lower() for k in kws)]
            if hits:
                pool = hits
            else:
                return None
        if prefer_price:
            priced = [o for o in pool if o.get("type") == "service_at_price"]
            if priced:
                return priced[0].get("title")
        return pool[0].get("title") if pool else None

    def hook_offer(self, *keywords: str) -> Tuple[Optional[str], bool]:
        """(offer title, is_merchants_own). Prefers the merchant's live offers."""
        own = self.find_offer(*keywords) if keywords else (self.offers_active[0] if self.offers_active else None)
        if own:
            return own, True
        if self.offers_active and not keywords:
            return self.offers_active[0], True
        cat = self.catalog_offer(*keywords) if keywords else self.catalog_offer()
        return cat, False

    # ------------------------------------------------------------------- reviews
    def review(self, sentiment: str) -> Optional[dict]:
        hits = [r for r in self.reviews if r.get("sentiment") == sentiment]
        return max(hits, key=lambda r: to_num(r.get("occurrences_30d")) or 0) if hits else None

    # -------------------------------------------------------------------- digest
    @property
    def digest(self) -> List[dict]:
        return self.cat.get("digest") or []

    def digest_item(self, item_id: Optional[str]) -> Optional[dict]:
        if not item_id:
            return None
        for d in self.digest:
            if d.get("id") == item_id:
                return d
        return None

    def digest_ref_from_payload(self) -> Optional[dict]:
        for k, v in self.payload.items():
            if isinstance(v, str) and (k.endswith("item_id") or k.endswith("alert_id") or k == "digest_id"):
                item = self.digest_item(v)
                if item:
                    return item
        return None

    def digest_by_kind(self, *kinds: str) -> Optional[dict]:
        for k in kinds:
            for d in self.digest:
                if (d.get("kind") or "").lower() == k:
                    return d
        return None

    def segment_count(self, segment: Optional[str]) -> Optional[Tuple[str, int]]:
        """Match a digest patient_segment ('high_risk_adults') to a customer_aggregate count."""
        if not segment:
            return None
        root = segment.lower().rstrip("s")
        for k, v in self.agg.items():
            if root in k.lower() and to_num(v):
                return humanize(root).replace('high risk', 'high-risk'), int(to_num(v))
        return None

    # ------------------------------------------------------------------- seasons
    def current_beat(self) -> Optional[dict]:
        beats = self.cat.get("seasonal_beats") or []
        if not beats:
            return None
        if not self.ref_date:
            return None
        month = self.ref_date.month
        for b in beats:
            if month in month_set(b.get("month_range", "")):
                return b
        # next upcoming beat
        best, best_gap = None, 13
        for b in beats:
            ms = month_set(b.get("month_range", ""))
            if not ms:
                continue
            gap = min((m - month) % 12 for m in ms)
            if gap < best_gap:
                best, best_gap = b, gap
        return best

    def top_trend(self) -> Optional[dict]:
        trends = self.cat.get("trend_signals") or []
        return max(trends, key=lambda t: to_num(t.get("delta_yoy")) or 0) if trends else None

    # ------------------------------------------------------------------- history
    def last_merchant_message(self) -> Optional[dict]:
        for h in reversed(self.history):
            if h.get("from") == "merchant" and h.get("body"):
                return h
        return None

    def history_mentions(self, *words: str) -> Optional[dict]:
        ws = [w.lower() for w in words if w and len(w) > 3]
        for h in reversed(self.history):
            body = (h.get("body") or "").lower()
            if any(w in body for w in ws):
                return h
        return None

    def vera_ignored_recently(self) -> bool:
        return bool(self.history) and self.history[-1].get("engagement") == "merchant_no_reply"

    # ------------------------------------------------------------------ customer
    @property
    def cname_raw(self) -> str:
        return ((self.c or {}).get("identity") or {}).get("name") or ""

    @property
    def cust_name(self) -> Optional[str]:
        n = self.cname_raw
        if not n or n.startswith("("):
            return None
        return re.sub(r"\s*\(.*\)", "", n).strip() or None

    @property
    def cust_parent(self) -> Optional[str]:
        m = re.search(r"parent:\s*([A-Za-z]+)", self.cname_raw)
        return m.group(1) if m else None

    @property
    def cust_lang(self) -> str:
        pref = (((self.c or {}).get("identity") or {}).get("language_pref") or "en").lower()
        if pref.startswith("hi"):
            return "hinglish"
        return "en"

    @property
    def cust_greeting(self) -> str:
        pref = (((self.c or {}).get("identity") or {}).get("language_pref") or "").lower()
        code = pref[:2]
        if self.cust_lang == "hinglish":
            return "Namaste"
        return REGIONAL_GREETING.get(code, "Hi")

    @property
    def cust_prefs(self) -> dict:
        return (self.c or {}).get("preferences") or {}

    @property
    def cust_rel(self) -> dict:
        return (self.c or {}).get("relationship") or {}

    @property
    def cust_state(self) -> str:
        return (self.c or {}).get("state") or ""

    def customer_consented(self) -> bool:
        if not self.c:
            return False
        prefs, consent = self.cust_prefs, (self.c.get("consent") or {})
        if prefs.get("reminder_opt_in") is False:
            return False
        if not consent.get("opted_in_at"):
            return False
        if str(prefs.get("channel", "")).startswith("none"):
            return False
        return True
