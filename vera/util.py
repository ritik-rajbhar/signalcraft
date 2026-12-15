"""Small, dependency-free formatting + parsing helpers shared by the composer and reply engine."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional, Sequence

# Cities where Hindi-English code-mix is the natural merchant register.
HINDI_BELT = {
    "delhi", "new delhi", "jaipur", "lucknow", "chandigarh", "noida", "gurgaon", "gurugram",
    "ghaziabad", "faridabad", "kanpur", "agra", "varanasi", "patna", "indore", "bhopal",
    "mumbai", "pune", "ahmedabad", "mohali", "panchkula", "dehradun",
}

REGIONAL_GREETING = {"ta": "Vanakkam", "te": "Namaskaram", "kn": "Namaskara", "mr": "Namaskar"}

HINGLISH_MARKERS = re.compile(
    r"\b(hai|hain|nahi|nahin|kya|kaise|karo|karna|kar do|kardo|haan|han|mujhe|aap|aapka|apka|"
    r"chahiye|theek|thik|bhai|ji|abhi|baad|mein|kal|accha|acha|bilkul|zaroor|bhejo|batao|"
    r"kitna|kitne|paisa|dukaan|samajh|chalo|jaldi|matlab|wala|wali)\b",
    re.IGNORECASE,
)
DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def stable_index(key: str, n: int) -> int:
    """Deterministic choice index — same inputs always pick the same variant."""
    if n <= 1:
        return 0
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest(), 16) % n


def stable_pick(seq: Sequence[Any], key: str) -> Any:
    return seq[stable_index(key, len(seq))] if seq else None


def to_num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d[\d,]*\.?\d*", str(v))
    if not m:
        return None
    try:
        return float(m.group().replace(",", ""))
    except ValueError:
        return None


def indian_group(n: float | int) -> str:
    """2410 -> '2,410'; 124000 -> '1,24,000' (Indian digit grouping)."""
    neg = n < 0
    n = abs(n)
    whole = int(round(n)) if float(n).is_integer() or abs(n) >= 100 else None
    if whole is None:
        return ("-" if neg else "") + f"{n:.1f}".rstrip("0").rstrip(".")
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if neg else "") + s


def inr(v: Any) -> str:
    n = to_num(v)
    return f"₹{indian_group(n)}" if n is not None else str(v)


def pct(x: Any, signed: bool = False, decimals: int = 0) -> str:
    """0.38 -> '38%'; -0.5 -> '-50%' (signed adds '+'); 40 (already a percent) -> '40%'."""
    n = to_num(x)
    if n is None:
        return str(x)
    val = n * 100 if abs(n) <= 1.5 else n
    s = f"{val:.{decimals}f}" if decimals else f"{round(val):d}"
    if signed and val > 0:
        s = "+" + s
    return s + "%"


def ctr_pct(x: Any) -> str:
    n = to_num(x)
    if n is None:
        return str(x)
    return f"{n * 100:.1f}%"


def parse_dt(v: Any) -> Optional[datetime]:
    if not v or not isinstance(v, str):
        return None
    s = v.strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d"):
        try:
            dt = datetime.fromisoformat(s) if fmt is None else datetime.strptime(s[:10], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def fmt_date(v: Any, with_year: bool = False) -> str:
    dt = parse_dt(v) if not isinstance(v, datetime) else v
    if not dt:
        return str(v)
    return f"{dt.day} {dt.strftime('%b')}" + (f" {dt.year}" if with_year else "")


def fmt_weekday_date(v: Any) -> str:
    dt = parse_dt(v) if not isinstance(v, datetime) else v
    if not dt:
        return str(v)
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}"


def fmt_time(v: Any) -> str:
    dt = parse_dt(v)
    if not dt:
        return str(v)
    h = dt.hour % 12 or 12
    suffix = "am" if dt.hour < 12 else "pm"
    return f"{h}{'' if dt.minute == 0 else ':%02d' % dt.minute}{suffix}"


def days_between(a: Any, b: Any) -> Optional[int]:
    da, db = (a if isinstance(a, datetime) else parse_dt(a)), (b if isinstance(b, datetime) else parse_dt(b))
    if not da or not db:
        return None
    return (db - da).days


def humanize(s: Any) -> str:
    if s is None:
        return ""
    s = str(s).replace("_", " ").strip()
    s = re.sub(r"\s+", " ", s)
    return s


_SENT_SPLIT = re.compile(r"(?<!\b[A-Z]\.)(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bSt\.)(?<!\bvs\.)(?<!\bNo\.)(?<=[.!?])\s+(?=[A-Z0-9'\"(])")


def split_sentences(text: str) -> list:
    return [s for s in _SENT_SPLIT.split((text or "").strip()) if s]


def first_sentence(text: str, max_len: int = 220) -> str:
    if not text:
        return ""
    parts = split_sentences(text)
    out = parts[0]
    if len(out) > max_len:
        out = out[: max_len - 1].rsplit(" ", 1)[0] + "…"
    return out.rstrip(".")


def sentences(text: str, n: int = 2) -> str:
    return " ".join(split_sentences(text)[:n]).strip()


def join_human(items: Iterable[str], conj: str = "and") -> str:
    items = [i for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + f" {conj} " + items[-1]


def is_hinglish(text: str) -> bool:
    if not text:
        return False
    if DEVANAGARI.search(text):
        return True
    return len(HINGLISH_MARKERS.findall(text)) >= 2 or bool(
        re.search(r"\b(haan|nahi|kar do|kardo|theek hai|chalo|bhai|mujhe|chahiye)\b", text, re.I)
    )


def norm_text(s: str) -> str:
    return re.sub(r"[^a-z0-9ऀ-ॿ ]+", "", re.sub(r"\s+", " ", (s or "").lower())).strip()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return now_utc().isoformat().replace("+00:00", "Z")


def slug_short(merchant_id: str) -> str:
    parts = (merchant_id or "").split("_")
    return "_".join(parts[:2]) if len(parts) >= 2 else merchant_id
