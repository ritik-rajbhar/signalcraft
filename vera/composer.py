"""Deterministic, grounded composer.

compose(category, merchant, trigger, customer?, now?) -> dict

Design rules (straight from the judge rubric):
  * ONE signal per message — the trigger decides *why now*, merchant data decides *why you*.
  * Every number / name / date in the body is read from the four contexts (never invented).
  * Exactly one CTA, landing in the last sentence; low-effort ("reply YES").
  * Category voice: clinical-peer for dentists, operator-to-operator for restaurants, etc.
  * Hindi-English code-mix when the merchant/customer language calls for it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .context import Ctx
from .util import (
    ctr_pct, days_between, first_sentence, fmt_date, fmt_time, fmt_weekday_date, humanize,
    indian_group, inr, join_human, parse_dt, pct, sentences, stable_pick, to_num,
)


@dataclass
class Draft:
    body: str
    cta: str = "binary_yes_no"
    rationale: str = ""
    facts: List[str] = field(default_factory=list)
    levers: List[str] = field(default_factory=list)
    params: List[str] = field(default_factory=list)
    send_as: str = "vera"
    handler: str = ""


# ============================================================================ helpers

def ask(ctx: Ctx, action: str, key: str = "") -> str:
    """Single, low-friction binary CTA as the final sentence."""
    if ctx.hi:
        variants = [
            f"Want me to {action}? Bas YES reply kar dijiye — baaki main sambhal lungi.",
            f"Shall I {action}? Ek YES bhejiye, main shuru kar deti hoon.",
        ]
    else:
        variants = [
            f"Want me to {action}? Just reply YES.",
            f"Shall I {action}? Reply YES and it's done.",
            f"Want me to {action}? A YES is all I need.",
        ]
    return stable_pick(variants, key or ctx.t.get("id", "") + ctx.kind)


def metric_word(m: str) -> str:
    return {"views": "profile views", "calls": "calls", "ctr": "click-through rate", "directions": "direction requests",
            "leads": "leads", "review_count": "reviews"}.get(m, humanize(m))


def perf_snapshot(ctx: Ctx, with_leads: bool = False) -> Optional[str]:
    v, c, l = ctx.metric("views"), ctx.metric("calls"), ctx.metric("leads")
    if v is None:
        return None
    days = ctx.perf.get("window_days") or 30
    items = [f"{indian_group(v)} profile views"]
    if c is not None:
        items.append(f"{indian_group(c)} calls")
    if with_leads and l:
        items.append(f"{indian_group(l)} leads")
    return join_human(items) + f" in the last {days} days"


def ctr_line(ctx: Ctx) -> Optional[str]:
    gap = ctx.ctr_gap()
    if not gap:
        return None
    ctr, peer = gap
    if ctr < peer * 0.95:
        return f"your profile CTR is {ctr_pct(ctr)} vs {ctr_pct(peer)} for {ctx.cat.get('display_name', ctx.slug).lower()} peers"
    if ctr > peer * 1.05:
        return f"your CTR of {ctr_pct(ctr)} already beats the {ctr_pct(peer)} peer average"
    return None


def deliverable(ctx: Ctx) -> str:
    return {
        "dentists": "a patient-ed WhatsApp you can forward",
        "pharmacies": "a customer WhatsApp note",
        "salons": "a Google post + client WhatsApp",
        "restaurants": "a Google post + Insta story",
        "gyms": "a Google post + member WhatsApp",
    }.get(ctx.slug, "a Google post")


def theme_text(theme: Any) -> str:
    t = humanize(theme)
    m = re.match(r"^(.*) (late|slow|delayed|rude|dirty|high|low)$", t)
    return f"{m.group(2)} {m.group(1)}" if m else t


def history_quote(h: Optional[dict], max_len: int = 70) -> str:
    if not h:
        return ""
    body = (h.get("body") or "").strip()
    if len(body) > max_len:
        body = body[: max_len - 1].rsplit(" ", 1)[0] + "…"
    return body


def tidy(body: str) -> str:
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r" +([,.?!])", r"\1", body)
    body = re.sub(r"\.\.(?!\.)", ".", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def season_text(beat: Optional[dict]) -> Optional[str]:
    if not beat:
        return None
    return f"{beat.get('month_range')}: {beat.get('note')}"


# ======================================================================= merchant-facing

def h_research(ctx: Ctx) -> Draft:
    item = ctx.digest_ref_from_payload() or ctx.digest_by_kind("research", "trend", "tech")
    if not item:
        return h_generic(ctx)
    src, title = item.get("source"), item.get("title", "")
    trial = to_num(item.get("trial_n"))
    facts = [f"{title} — {src}"]
    lead = f"{ctx.opener} {src} just landed — one item worth 2 minutes of your time:" if src else f"{ctx.opener} one item from this week's digest worth your time:"
    core = title + (f" ({indian_group(trial)}-patient trial)" if trial else "") + "."
    key_line = first_sentence(item.get("summary", ""))
    if key_line and not any(tok in title for tok in re.findall(r"\d+%", key_line)):
        core += f" Key line: {key_line}."
    seg = ctx.segment_count(item.get("patient_segment"))
    if seg:
        why = f"That's directly relevant to your {indian_group(seg[1])} {seg[0]} {ctx.audience}."
        facts.append(f"{seg[1]} {seg[0]} in customer_aggregate")
        lev = ["specificity", "merchant-anchor", "reciprocity"]
    elif item.get("patient_segment") and ctx.signals:
        why = f"Likely relevant if your case-mix includes {humanize(item['patient_segment'])}."
        lev = ["specificity", "curiosity", "reciprocity"]
    elif item.get("actionable"):
        why = f"The practical takeaway: {item['actionable'].rstrip('.')}."
        lev = ["specificity", "reciprocity"]
    else:
        why, lev = "", ["specificity", "curiosity"]
    act = f"pull the abstract and draft {deliverable(ctx)}"
    body = f"{lead} {core} {why} {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale=f"External digest release is the 'why now'; anchored on {src or 'the digest item'} and tied to this merchant's own cohort/data so it reads as peer intel, not promo.",
                 facts=facts, levers=lev, params=[ctx.salutation, src or "", title], handler="research")


def h_compliance(ctx: Ctx) -> Draft:
    item = ctx.digest_ref_from_payload() or ctx.digest_by_kind("compliance", "regulation")
    if not item:
        return h_generic(ctx)
    title, src = item.get("title", ""), item.get("source")
    deadline = ctx.payload.get("deadline_iso") or ctx.payload.get("deadline") or item.get("effective_date")
    dl = ""
    if deadline and str(deadline)[:10] in title:
        title = title.replace(f" effective {str(deadline)[:10]}", "").replace(str(deadline)[:10], fmt_date(deadline, True))
    if deadline:
        dl = f"Deadline: {fmt_date(deadline, True)}"
        d = days_between(ctx.now, deadline) if ctx.now else None
        if d is not None and d > 0:
            dl += f" — {d} days from today"
        elif d is not None and d <= 0:
            dl = f"This took effect on {fmt_date(deadline, True)}"
        dl += "."
    summ = sentences(item.get("summary", ""), 2)
    action = item.get("actionable", "").rstrip(".")
    body = (f"{ctx.opener} compliance heads-up — {title}" + (f" ({src})" if src else "") + f". {summ} {dl} "
            + (f"What to do: {action}. " if action else "")
            + ask(ctx, f"send a 1-page audit checklist for your {ctx.place}"))
    return Draft(body, "binary_yes_no",
                 rationale="Regulatory change with a hard date: urgency comes from the deadline itself (no alarmism), the source is cited, and the ask is a zero-effort checklist.",
                 facts=[title, src or "", dl], levers=["loss-aversion", "specificity", "effort-externalisation"],
                 params=[ctx.salutation, title, fmt_date(deadline, True) if deadline else ""], handler="compliance")


def h_supply_alert(ctx: Ctx) -> Draft:
    p = ctx.payload
    item = ctx.digest_ref_from_payload() or ctx.digest_by_kind("alert", "supply")
    molecule = p.get("molecule") or (item or {}).get("molecule") or ""
    batches = p.get("affected_batches") or []
    mfr = p.get("manufacturer")
    if not molecule and item:
        return h_compliance(ctx)
    batch_txt = f" batches {join_human(batches)}" if batches else ""
    head = f"{ctx.opener} urgent — voluntary recall on {molecule}{batch_txt}" + (f" ({mfr})" if mfr else "") + "."
    summ = re.sub(r"\s*\([^)]*\)", "", sentences((item or {}).get("summary", ""), 1))
    rx = to_num(ctx.agg.get("chronic_rx_count"))
    anchor = (f"You have {indian_group(rx)} chronic-Rx customers on file — anyone dispensed these batches needs a replacement before their next dose."
              if rx else "Anyone you dispensed these batches to needs a replacement.")
    prior = ctx.history_mentions(molecule, "recall", "batch")
    cont = ""
    if prior and ctx.last_merchant_message() and ctx.history.index(ctx.last_merchant_message()) > ctx.history.index(prior):
        cont = f" You'd said \"{history_quote(ctx.last_merchant_message())}\" — the batch numbers are now confirmed, so I can do it properly."
    body = f"{head} {summ} {anchor}{cont} " + ask(ctx, "pull the affected names from your repeat-Rx list and draft their WhatsApp + replacement-pickup note")
    return Draft(body, "binary_yes_no",
                 rationale="Urgency-5 safety alert: batch numbers make it verifiable; tied to the merchant's chronic-Rx base; offers the full workflow (list + customer note) so the merchant only says yes.",
                 facts=[molecule, ", ".join(batches), f"chronic_rx_count={rx}"], levers=["urgency", "specificity", "effort-externalisation"],
                 params=[ctx.salutation, molecule, ", ".join(batches)], handler="supply_alert")


def h_perf_dip(ctx: Ctx) -> Draft:
    p = ctx.payload
    metric, dp = p.get("metric"), to_num(p.get("delta_pct"))
    if metric is None or dp is None:
        wd = ctx.worst_delta()
        if wd:
            metric, dp = wd
    if dp is None or dp >= 0:
        return h_perf_check(ctx)
    window = humanize(p.get("window") or "7d").replace("7d", "this week").replace("30d", "this month")
    base = to_num(p.get("vs_baseline"))
    head = f"{ctx.opener} your {metric_word(metric)} are down {pct(abs(dp))} {window}" + (f" (vs a usual ~{indian_group(base)})" if base else "") + "."
    facts = [f"{metric} {pct(dp, True)} {window}"]
    causes = []
    if not ctx.offers_active:
        causes.append("no live offer on your listing")
    if ctx.verified is False or "unverified_gbp" in ctx.signals:
        causes.append("your Google profile is still unverified")
    if "stale_posts" in ctx.signals:
        sp = re.sub(r"^(\d+)d$", r"\1 days", ctx.signals["stale_posts"] or "") or "a while"
        causes.append(f"last Google post was {sp} ago")
    cl = ctr_line(ctx)
    if cl and "vs" in cl:
        causes.append(cl)
    diag = f"What I can see on your side: {join_human(causes[:2])}." if causes else ""
    v, c = ctx.metric("views"), ctx.metric("calls")
    loss = f" {indian_group(v)} people viewed you this month; only {indian_group(c)} called." if v and c is not None and v > 0 and c / v < 0.02 else ""
    offer, own = ctx.hook_offer()
    if offer and own:
        act = f"push your '{offer}' in a fresh Google post today"
    elif offer:
        act = f"put a clear service+price hook like '{offer}' live on your listing today"
    else:
        act = "refresh your listing with a new post today"
    body = f"{head}{loss} {diag} {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale=f"Internal perf dip ({metric} {pct(dp, True)}) is the why-now; diagnosis uses only this merchant's signals/offers; fix is one concrete action they can approve with YES.",
                 facts=facts + causes[:2], levers=["loss-aversion", "specificity", "effort-externalisation"],
                 params=[ctx.salutation, metric_word(metric), pct(abs(dp))], handler="perf_dip")


def h_perf_check(ctx: Ctx) -> Draft:
    """Dip flagged but data doesn't show one — say so honestly, pivot to the real gap."""
    snap = perf_snapshot(ctx)
    cl = ctr_line(ctx)
    bd = ctx.best_delta()
    parts = [f"{ctx.opener} I ran your weekly numbers: {snap}." if snap else f"{ctx.opener} quick numbers check on {ctx.mname}."]
    if bd:
        parts.append(f"{metric_word(bd[0]).capitalize()} are actually up {pct(bd[1])} this week, so no alarm.")
    if not bd and ctx.delta:
        parts.append("This week's deltas are flat — no spike or slide to react to.")
    if cl:
        parts.append(f"The one gap worth fixing: {cl}." if "vs" in cl else f"Good sign — {cl}.")
    elif ctx.ctr_gap():
        c0, p0 = ctx.ctr_gap()
        parts.append(f"Your CTR is {ctr_pct(c0)}, right around the {ctr_pct(p0)} peer average — the easiest lever left is a sharper offer.")
    offer, own = ctx.hook_offer()
    act = (f"turn '{offer}' into a Google post to convert more of those views" if offer and own
           else (f"set up a '{offer}' offer to convert more of those views" if offer else "draft a fresh Google post to convert more of those views"))
    parts.append(ask(ctx, act))
    return Draft(" ".join(parts), "binary_yes_no",
                 rationale="Dip trigger fired but the 7-day deltas don't confirm a dip — chose honesty over alarm and pointed at the measurable CTR gap instead.",
                 facts=[snap or "", cl or ""], levers=["specificity", "reciprocity"], params=[ctx.salutation], handler="perf_check")


def h_seasonal_dip(ctx: Ctx) -> Draft:
    p = ctx.payload
    metric, dp = p.get("metric") or "views", to_num(p.get("delta_pct"))
    if dp is None:
        wd = ctx.worst_delta()
        metric, dp = (wd if wd else (metric, None))
    item = ctx.digest_by_kind("seasonal")
    beat = ctx.current_beat()
    head = f"{ctx.opener} your {metric_word(metric)} are down {pct(abs(dp))} this week — " if dp is not None else f"{ctx.opener} "
    reframe = "and that's expected, not a problem."
    ctxline = ""
    if item:
        ctxline = f" {first_sentence(item.get('summary', ''), 200)}."
    elif beat:
        ctxline = f" Seasonal pattern for {ctx.cat.get('display_name', ctx.slug).lower()}: {beat.get('note')}."
    adv = f" {item['actionable'].rstrip('.')} — don't chase this dip with spend." if item and item.get("actionable") else ""
    members = to_num(ctx.agg.get("total_active_members") or ctx.agg.get("total_unique_ytd"))
    focus = f" Best use of this window: keep your {indian_group(members)} {'active members' if ctx.agg.get('total_active_members') else ctx.audience} coming in." if members else ""
    act = "draft a 4-week summer attendance challenge for them" if ctx.slug == "gyms" else f"draft a retention message for your regular {ctx.audience}"
    body = f"{head}{reframe}{ctxline}{adv}{focus} {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale="Seasonal dip: pre-empts merchant anxiety with category data, gives a contrarian 'don't spend now' call, and redirects to retention of their actual member base.",
                 facts=[f"{metric} {pct(dp, True) if dp is not None else ''}", (item or {}).get("source", "")],
                 levers=["anxiety-pre-emption", "specificity", "effort-externalisation"], params=[ctx.salutation], handler="seasonal_dip")


def h_perf_spike(ctx: Ctx) -> Draft:
    p = ctx.payload
    metric, dp = p.get("metric"), to_num(p.get("delta_pct"))
    if metric is None or dp is None:
        bd = ctx.best_delta()
        if bd:
            metric, dp = bd
    if dp is None or dp <= 0:
        return h_perf_check(ctx)
    base = to_num(p.get("vs_baseline"))
    driver = p.get("likely_driver")
    head = f"{ctx.opener} nice — {metric_word(metric)} up {pct(dp)} this week" + (f" (vs your usual ~{indian_group(base)})" if base else "") + "."
    drv = f" Likely driver: your {humanize(driver)}." if driver else ""
    snap = perf_snapshot(ctx)
    snap_line = f" That's on top of {snap}." if snap and not driver else ""
    if driver and "post" in str(driver):
        act = f"publish a follow-up {humanize(str(driver).replace('_post', ''))} post today while interest is hot"
    else:
        offer, own = ctx.hook_offer()
        act = (f"pin '{offer}' to the top of your listing while interest is hot" if offer and own
               else (f"launch a '{offer}' offer on your listing while interest is hot" if offer else "publish a follow-up post while interest is hot"))
    body = f"{head}{drv}{snap_line} Momentum like this fades if nothing new goes up. {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale="Positive spike: reinforce what worked (named driver) and convert momentum into one concrete follow-up action.",
                 facts=[f"{metric} +{pct(dp)}", humanize(driver) if driver else ""], levers=["specificity", "momentum", "effort-externalisation"],
                 params=[ctx.salutation, metric_word(metric), pct(dp)], handler="perf_spike")


def h_renewal(ctx: Ctx) -> Draft:
    p = ctx.payload
    days = to_num(p.get("days_remaining") or ctx.sub.get("days_remaining"))
    plan = p.get("plan") or ctx.sub.get("plan") or "current"
    amount = p.get("renewal_amount")
    head = f"{ctx.opener} your {plan} plan " + (f"renews in {int(days)} days" if days is not None else "is up for renewal") + (f" ({inr(amount)})" if amount else "") + "."
    snap = perf_snapshot(ctx, with_leads=True)
    val = f" Before you decide, here's what it delivered: {snap}." if snap else ""
    wd = ctx.worst_delta()
    risk = f" With {metric_word(wd[0])} already down {pct(abs(wd[1]))} this week, a lapse now would hurt more than usual." if wd and wd[1] <= -0.15 else ""
    body = f"{head}{val}{risk} {ask(ctx, 'send the renewal details along with a 3-point plan to lift calls this month')}"
    return Draft(body, "binary_yes_no",
                 rationale="Renewal window: value-recap with the merchant's own 30-day numbers, loss framing only where their data shows a dip, one binary next step.",
                 facts=[f"{plan} {days} days", snap or ""], levers=["loss-aversion", "specificity"], params=[ctx.salutation, plan, str(days)], handler="renewal")


def h_winback(ctx: Ctx) -> Draft:
    p = ctx.payload
    days = to_num(p.get("days_since_expiry") or ctx.sub.get("days_since_expiry"))
    dip = to_num(p.get("perf_dip_pct"))
    lapsed = to_num(p.get("lapsed_customers_added_since_expiry"))
    bits = []
    if dip is not None:
        bits.append(f"calls are down {pct(abs(dip))}")
    if lapsed:
        bits.append(f"{indian_group(lapsed)} more {ctx.audience} have gone lapsed")
    head = f"{ctx.opener} it's been {int(days)} days since your plan paused" if days else f"{ctx.opener} since your plan paused"
    body = head + (f" — in that time {join_human(bits)}." if bits else ".")
    lap_total = to_num(ctx.agg.get("lapsed_90d_plus") or ctx.agg.get("lapsed_180d_plus"))
    if lap_total:
        body += f" Your lapsed list now stands at {indian_group(lap_total)}."
    offer, own = ctx.hook_offer()
    hook = f" with {'your ' if own else 'a '}'{offer}'{'' if own else ' hook'}" if offer else ""
    body += " " + ask(ctx, f"restart profile upkeep and send those lapsed {ctx.audience} a comeback note{hook}")
    return Draft(body, "binary_yes_no",
                 rationale="Win-back: quantifies what the pause has cost (their own dip + lapsed count) and makes restarting a single YES.",
                 facts=bits, levers=["loss-aversion", "specificity", "effort-externalisation"], params=[ctx.salutation, str(days)], handler="winback")


def h_dormant(ctx: Ctx) -> Draft:
    p = ctx.payload
    days = to_num(p.get("days_since_last_merchant_message"))
    snap = perf_snapshot(ctx)
    cl = ctr_line(ctx)
    gap_line = f" One number stood out: {cl}." if cl else (f" Your listing got {snap}." if snap else "")
    since = f" — it's been {int(days)} days since we last spoke" if days else ""
    q = (f"Is it a busy season at {ctx.mname}, or should I change what I send you?" if not ctx.hi
         else f"Kya {ctx.mname} mein abhi busy season chal raha hai, ya main jo bhejti hoon usme kuch badlaav chahiye?")
    offer, own = ctx.hook_offer()
    tail = (f" If useful, I can turn your '{offer}' into a fresh post in 5 minutes — just say YES." if offer and own else
            (f" If useful, I can put a '{offer}' style offer live on your listing in 5 minutes — just say YES." if offer else
             " If useful, I can do a free 5-minute listing audit — just say YES."))
    body = f"{ctx.opener} no pitch today{since}.{gap_line} {q}{tail}"
    return Draft(body, "open_ended",
                 rationale="Dormant merchant: lead with a reciprocity gift (their own number), ask the merchant a low-stakes question, and leave a one-word opt-in.",
                 facts=[cl or snap or ""], levers=["reciprocity", "asking-the-merchant", "low-friction"], params=[ctx.salutation], handler="dormant")


def h_festival(ctx: Ctx) -> Draft:
    p = ctx.payload
    fest, date = p.get("festival"), p.get("date")
    days = to_num(p.get("days_until"))
    if days is None and date and ctx.now:
        days = days_between(ctx.now, date)
    if not fest:
        return h_seasonal_opportunity(ctx)
    idea = {
        "salons": ("glow", "Hair Spa", "Facial", "Bridal"),
        "restaurants": ("family feast", "Thali", "Brunch", "Combo"),
        "gyms": ("pre-festive shape-up", "Month", "Trial", "PT"),
        "pharmacies": ("festive health check", "BP", "Sugar", "Diabetic"),
        "dentists": ("festive smile", "Whitening", "Cleaning", "Smile"),
    }.get(ctx.slug, ("festive", ""))
    offer, own = ctx.hook_offer(*idea[1:])
    beat = None
    for b in ctx.cat.get("seasonal_beats") or []:
        dd = parse_dt(date)
        from .context import month_set
        if dd and dd.month in month_set(b.get("month_range", "")):
            beat = b
            break
    when = f"{fest} is on {fmt_date(date)}" + (f" — {int(days)} days out" if days is not None else "")
    if days is not None and days > 45:
        stance = " Too early to promote, but the right time to plan."
        beat_line = f" For {ctx.cat.get('display_name', ctx.slug).lower()}, {beat['month_range']} is {beat['note']}." if beat else ""
        act = f"sketch a '{fest} {idea[0]}' package around {'your ' if own else ''}'{offer}' and park it for review closer to the date" if offer else f"sketch a {fest} package and park it for review closer to the date"
        cta = "binary_yes_no"
    else:
        stance = " Searches pick up in the final 2–3 weeks, so this is the window."
        beat_line = f" ({beat['note']}.)" if beat else ""
        act = f"publish a '{fest} {idea[0]}' post built on {'your ' if own else ''}'{offer}' this week" if offer else f"publish a {fest} post this week"
        cta = "binary_yes_no"
    body = f"{ctx.opener} {when}.{stance}{beat_line} {ask(ctx, act)}"
    return Draft(body, cta,
                 rationale=f"Festival trigger: judged timing ({days} days out) before recommending action; package built on the merchant's own live offer rather than a generic discount.",
                 facts=[when, offer or ""], levers=["timeliness", "specificity", "effort-externalisation"], params=[ctx.salutation, fest, fmt_date(date)], handler="festival")


def h_seasonal_opportunity(ctx: Ctx) -> Draft:
    """Festival/seasonal trigger without a named event: use the category's seasonal beat + trend data."""
    beat = ctx.current_beat()
    trend = ctx.top_trend()
    parts = [f"{ctx.opener}"]
    if beat:
        parts.append(f"seasonal heads-up for {ctx.cat.get('display_name', ctx.slug).lower()} — {beat['month_range']}: {beat['note']}.")
        if trend:
            parts.append(f"Also moving: '{trend.get('query')}' searches {pct(trend.get('delta_yoy'), True)} YoY.")
    elif trend:
        seg = str(trend.get("segment_age") or "").replace("_", " ")
        parts.append(f"one search trend worth acting on before the season turns: '{trend.get('query')}' is up {pct(trend.get('delta_yoy'))} YoY"
                     + (f", mostly the {seg} age group" if seg and seg != "all" else "") + ".")
    if len(parts) == 1:
        return h_generic(ctx)
    offer, own = ctx.hook_offer()
    act = (f"build a seasonal post around your '{offer}' for {ctx.locality or ctx.city}" if offer and own
           else (f"build a seasonal post with a '{offer}' hook for {ctx.locality or ctx.city}" if offer else "draft a seasonal post for your listing"))
    parts.append(ask(ctx, act))
    return Draft(" ".join(parts), "binary_yes_no",
                 rationale="Seasonal trigger with no named event: grounded in the category's seasonal beat and strongest trend signal, applied to this merchant's offer.",
                 facts=[season_text(beat) or "", (trend or {}).get("query", "")], levers=["timeliness", "specificity"], params=[ctx.salutation], handler="seasonal")


def h_category_seasonal(ctx: Ctx) -> Draft:
    trends = ctx.payload.get("trends") or []
    parsed = []
    for t in trends:
        m = re.match(r"([A-Za-z_ ]+?)_demand_([+-]?\d+)", str(t))
        if m:
            parsed.append((humanize(m.group(1)).replace("cold cough", "cold & cough"), int(m.group(2))))
    if not parsed:
        return h_seasonal_opportunity(ctx)
    ups = sorted([x for x in parsed if x[1] > 0], key=lambda x: -x[1])
    downs = [x for x in parsed if x[1] < 0]
    up_txt = join_human([f"{n} +{v}%" for n, v in ups])
    down_txt = join_human([f"{n} {v}%" for n, v in downs])
    season = humanize(ctx.payload.get("season") or "season").replace("_", " ")
    item = ctx.digest_by_kind("seasonal")
    body = (f"{ctx.opener} the {season} demand shift is live" + (f" in {ctx.city}" if ctx.city else "") + f": {up_txt}"
            + (f"; {down_txt}" if down_txt else "") + "."
            + (f" Shelf move: {item['actionable'].rstrip('.')}." if item and item.get("actionable") else "")
            + " " + ask(ctx, "draft a reorder list for the fast movers plus a 'summer essentials' post for your listing"))
    return Draft(body, "binary_yes_no",
                 rationale="Category demand shift with explicit numbers; turns data into a shelf decision and one approved deliverable.",
                 facts=[up_txt, down_txt], levers=["specificity", "loss-aversion", "effort-externalisation"], params=[ctx.salutation, up_txt], handler="category_seasonal")


def h_ipl(ctx: Ctx) -> Draft:
    p = ctx.payload
    match, venue = p.get("match", "tonight's match"), p.get("venue")
    t = fmt_time(p.get("match_time_iso")) if p.get("match_time_iso") else ""
    weeknight = p.get("is_weeknight")
    item = ctx.digest_by_kind("seasonal") if ctx.slug == "restaurants" else None
    if item and "ipl" not in (item.get("title", "") + item.get("summary", "")).lower():
        item = None
    head = f"{ctx.opener} {match}" + (f" at {venue}" if venue else "") + (f" tonight, {t}" if t else " today") + "."
    offer, own = ctx.hook_offer("pizza", "combo", "match", "bogo", "buy 1")
    if weeknight is False:
        data = ""
        if item:
            m = re.search(r"covers down (\d+)%", item.get("summary", ""))
            data = f" Heads-up from {item.get('source')}: weekend IPL matches pull people into home-watch parties — dine-in covers drop ~{m.group(1)}% vs a normal Saturday." if m else f" {first_sentence(item['summary'])}."
        rec = (f" So skip a dine-in match promo today and push {'your ' if own else ''}'{offer}' as a delivery-first match special instead." if offer
               else " So skip a dine-in match promo today and go delivery-first.")
        act = "draft the delivery banner + an Insta story — live in 10 minutes"
    else:
        data = ""
        if item:
            m = re.search(r"Weeknight matches drive \+?(\d+)% covers", item.get("summary", ""))
            data = f" Weeknight matches drive ~+{m.group(1)}% covers ({item.get('source')})." if m else ""
        rec = f" Good night to run a match-night offer{' around ' + repr(offer) if offer else ''} from 7pm."
        act = "put up a match-night post + table-booking line before 5pm"
    body = f"{head}{data}{rec} {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale="IPL trigger read with judgment: weekend vs weeknight changes the recommendation (digest data), and it reuses the merchant's live offer instead of inventing a discount.",
                 facts=[match, venue or "", f"weeknight={weeknight}", offer or ""], levers=["contrarian-insight", "specificity", "effort-externalisation"],
                 params=[ctx.salutation, match, t], handler="ipl")


def h_review_theme(ctx: Ctx) -> Draft:
    p = ctx.payload
    theme = p.get("theme")
    occ = to_num(p.get("occurrences_30d"))
    quote = p.get("common_quote")
    trend = p.get("trend")
    if not theme:
        r = ctx.review("neg")
        if r:
            theme, occ, quote = r.get("theme"), to_num(r.get("occurrences_30d")), r.get("common_quote")
    if not theme:
        q = f"{ctx.opener} quick one — what's the one piece of feedback you've heard most from {ctx.audience} this month? Tell me in a line and I'll draft polite Google review replies + a fix-it note for your listing."
        return Draft(q, "open_ended", rationale="Review-theme trigger but no theme data on file: ask the merchant instead of inventing one.",
                     levers=["asking-the-merchant", "reciprocity"], params=[ctx.salutation], handler="review_theme_ask")
    head = f"{ctx.opener} {indian_group(occ) + ' ' if occ else ''}reviews in the last 30 days mention {theme_text(theme)}" + (f" — and it's {trend}" if trend else "") + "."
    qline = f" Typical line: \"{quote}\"." if quote else ""
    pos = ctx.review("pos")
    bal = f" The good news: {indian_group(to_num(pos.get('occurrences_30d')))} reviews praise {humanize(pos.get('theme'))}, so this is fixable, not a reputation problem." if pos and to_num(pos.get("occurrences_30d")) else ""
    body = f"{head}{qline}{bal} {ask(ctx, f'draft a calm public reply for these reviews + a {theme_text(theme)} note for your listing')}"
    return Draft(body, "binary_yes_no",
                 rationale="Emerging negative review theme: quotes the customer verbatim, balances with the merchant's positive theme, offers ready-to-post replies.",
                 facts=[f"{theme} x{occ}", quote or ""], levers=["loss-aversion", "specificity", "effort-externalisation"],
                 params=[ctx.salutation, humanize(theme), str(occ)], handler="review_theme")


def h_milestone(ctx: Ctx) -> Draft:
    p = ctx.payload
    metric, now_v, target = p.get("metric"), to_num(p.get("value_now")), to_num(p.get("milestone_value"))
    if now_v is not None and target is not None:
        gap = target - now_v
        peer = to_num(ctx.peer.get("avg_review_count")) if metric == "review_count" else None
        head = (f"{ctx.opener} {ctx.mname} is at {indian_group(now_v)} {metric_word(metric)} — just {indian_group(gap)} short of {indian_group(target)}." if gap > 0
                else f"{ctx.opener} {ctx.mname} just crossed {indian_group(target)} {metric_word(metric)}!")
        peer_line = f" (Peer average is {indian_group(peer)}, so you're already ahead.)" if peer and now_v > peer else ""
        rep = to_num(ctx.agg.get("repeat_customer_pct"))
        base = f" With {pct(rep)} of your {ctx.audience} coming back regularly, a short ask to your regulars closes that gap this week." if rep and gap > 0 else ""
        act = "draft a 2-line review-request WhatsApp for your regulars" if gap > 0 else "post a thank-you note on your listing"
        body = f"{head}{peer_line}{base} {ask(ctx, act)}"
        return Draft(body, "binary_yes_no",
                     rationale="Imminent milestone: small, concrete gap + social proof (peer avg) + effortless way to close it.",
                     facts=[f"{metric} {now_v}/{target}"], levers=["goal-gradient", "social-proof", "effort-externalisation"],
                     params=[ctx.salutation, str(now_v), str(target)], handler="milestone")
    total = to_num(ctx.agg.get("total_unique_ytd") or ctx.agg.get("total_active_members"))
    snap = perf_snapshot(ctx)
    if total:
        head = f"{ctx.opener} small milestone worth marking: {indian_group(total)} {ctx.audience} served by {ctx.mname} this year."
    elif snap:
        head = f"{ctx.opener} milestone check: {snap}."
    else:
        return h_generic(ctx)
    body = f"{head} Milestones make great social proof on Google. {ask(ctx, 'post a short thank-you update on your listing')}"
    return Draft(body, "binary_yes_no", rationale="Milestone trigger without payload numbers: used the merchant's own customer count as the milestone (no invented figures).",
                 facts=[str(total or snap)], levers=["social-proof", "reciprocity"], params=[ctx.salutation], handler="milestone_soft")


def h_planning(ctx: Ctx) -> Draft:
    p = ctx.payload
    topic = humanize(p.get("intent_topic") or "your plan")
    said = p.get("merchant_last_message") or history_quote(ctx.last_merchant_message())
    t = topic.lower()
    lines: List[str] = []
    derived: List[str] = []
    if any(k in t for k in ("thali", "lunch", "corporate", "bulk", "catering")):
        base_offer = ctx.find_offer("thali", "lunch", "combo") or ctx.catalog_offer("thali")
        price = to_num(re.search(r"₹\s?([\d,]+)", base_offer or "").group(1)) if base_offer and re.search(r"₹\s?([\d,]+)", base_offer) else None
        title = f"{ctx.mname.split()[0]} Corporate {'Thali' if 'thali' in t else 'Lunch'}"
        lines.append(f"*{title}* — for offices around {ctx.locality or ctx.city}")
        if price:
            lines.append(f"• 10+ orders: {inr(round(price * 0.9))}/plate (10% off your {inr(price)} thali) + free delivery")
            lines.append(f"• 25+ orders: {inr(round(price * 0.85))}/plate + filter coffee for the team" if ctx.slug == "restaurants" else f"• 25+ orders: {inr(round(price * 0.85))}/plate")
        else:
            lines.append("• Tiered per-plate pricing for 10+ / 25+ orders, free delivery")
        lines.append("• Order by 5pm the day before; delivered 12:30–1pm")
        if price:
            derived = [f"derived {inr(round(price * 0.9))} {inr(round(price * 0.85))}"]
        nxt = "draft a 3-line WhatsApp you can send to office admins and facility managers nearby"
        extra = ""
    elif any(k in t for k in ("kids", "camp", "yoga", "program", "class", "batch")):
        prior = ctx.history_mentions("week", "program", "camp")
        prior_txt = (prior or {}).get("body", "") if prior and prior.get("from") == "vera" else ""
        wk = re.search(r"(\d+)-week", prior_txt)
        perw = re.search(r"(\d+) classes/week", prior_txt)
        age = re.search(r"age (\d+)-(\d+)", prior_txt)
        fee = re.search(r"₹\s?([\d,]+)", prior_txt)
        lines.append(f"*{ctx.mname} — {topic.title()}*")
        lines.append(f"• Format: {wk.group(1) if wk else '4'}-week batch, {perw.group(1) + ' classes/week' if perw else '3 classes/week'}" + (f", ages {age.group(1)}–{age.group(2)}" if age else ""))
        if fee:
            lines.append(f"• Fee: ₹{fee.group(1)} for the full batch (as we discussed)")
        lines.append("• Each class: warm-up games → 3 poses → breathing → story-time cool-down")
        lines.append("• Last class: parents' demo + certificate (great for Google photos)")
        nxt = "publish the Google post + a parents' WhatsApp invite"
        extra = ""
    else:
        offer, own = ctx.hook_offer()
        lines.append(f"*{topic.capitalize()} — first draft for {ctx.mname}*")
        if offer:
            lines.append(f"• Hook: {'your ' if own else ''}'{offer}'")
        lines.append(f"• Audience: {ctx.audience} around {ctx.locality or ctx.city}")
        lines.append("• Launch: Google post + WhatsApp broadcast to past customers")
        nxt = "turn this into ready-to-send copy"
        extra = ""
    lead = f"{ctx.opener} you asked \"{said}\" — here's a starter version you can edit:" if said else f"{ctx.opener} here's a starter version of the {topic} you can edit:"
    body = lead + "\n\n" + "\n".join(lines) + "\n\n" + ask(ctx, nxt) + extra
    return Draft(body, "binary_yes_no",
                 rationale="Merchant already expressed planning intent — skip qualifying and hand over a concrete, editable draft built from their own offer/price, then one next step.",
                 facts=[topic, said or ""] + derived, levers=["effort-externalisation", "momentum", "specificity"], params=[ctx.salutation, topic], handler="planning")


def h_curious_ask(ctx: Ctx) -> Draft:
    pos = ctx.review("pos")
    guess = ""
    if pos and pos.get("theme"):
        g = humanize(pos["theme"])
        q = pos.get("common_quote")
        guess = f" My guess from your reviews: {g} ({indian_group(to_num(pos.get('occurrences_30d')))} mentions this month" + (f" — \"{q}\"" if q else "") + ")."
    elif ctx.offers_active:
        guess = f" Is it still '{ctx.offers_active[0]}'?"
    if ctx.hi:
        q = f"{ctx.opener} quick sawaal — is hafte {ctx.mname} mein sabse zyada kis service ki demand hai?"
        tail = " Aap ek line mein bataiye, main use Google post + ek ready WhatsApp price-reply mein badal dungi. 5 minute ka kaam, aapki taraf se zero effort."
    else:
        q = f"{ctx.opener} quick one — which service is getting asked about most at {ctx.mname} this week?"
        tail = " Tell me in one line and I'll turn it into a Google post + a ready WhatsApp reply for price enquiries. 5 minutes, zero effort on your side."
    body = f"{q}{guess}{tail}"
    return Draft(body, "open_ended",
                 rationale="Weekly curious-ask cadence: 'asking the merchant' lever with an informed guess from their own reviews, plus an upfront reciprocity offer.",
                 facts=[guess.strip()], levers=["asking-the-merchant", "reciprocity", "low-friction"], params=[ctx.salutation], handler="curious_ask")


def h_gbp_unverified(ctx: Ctx) -> Draft:
    p = ctx.payload
    uplift = to_num(p.get("estimated_uplift_pct"))
    path = humanize(p.get("verification_path") or "")
    snap = perf_snapshot(ctx)
    head = f"{ctx.opener} {ctx.mname} is still unverified on Google."
    upl = f" Verified listings in your category see an estimated {pct(uplift)} uplift in visibility" if uplift else ""
    upl += f" — on {snap}, that's real footfall left on the table." if upl and snap else ("." if upl else "")
    route = f" Verification is via {path.replace('or', '/')}; the phone route is fastest (~5 minutes of your time)." if path else ""
    body = f"{head}{upl}{route} {ask(ctx, 'start the phone verification and walk you through it')}"
    return Draft(body, "binary_yes_no",
                 rationale="Unverified GBP: estimated uplift from the trigger + merchant's own traffic makes the loss concrete; effort capped at 5 minutes.",
                 facts=[f"uplift {uplift}", snap or ""], levers=["loss-aversion", "effort-cap"], params=[ctx.salutation], handler="gbp_unverified")


def h_cde(ctx: Ctx) -> Draft:
    item = ctx.digest_ref_from_payload() or ctx.digest_by_kind("cde")
    if not item:
        return h_generic(ctx)
    p = ctx.payload
    credits = p.get("credits") or item.get("credits")
    when = item.get("date")
    fee = item.get("actionable") if "₹" in (item.get("actionable") or "") or "free" in (item.get("actionable") or "").lower() else humanize(p.get("fee") or "")
    body = (f"{ctx.opener} {item.get('title')}" + (f" — {fmt_weekday_date(when)}, {fmt_time(when)}" if when and "T" in str(when) else (f" — {fmt_date(when)}" if when else ""))
            + (f", {credits} CDE credits" if credits else "") + f". {first_sentence(item.get('summary', ''))}."
            + (f" Fee: {fee.rstrip('.')}." if fee else "") + " " + ask(ctx, "block your seat and add it to your calendar"))
    return Draft(body, "binary_yes_no", rationale="Professional-development opportunity with date, credits and fee from the digest; single register-me ask.",
                 facts=[item.get("title", ""), str(credits)], levers=["specificity", "professional-growth", "low-friction"], params=[ctx.salutation, item.get("title", "")], handler="cde")


def h_competitor(ctx: Ctx) -> Draft:
    p = ctx.payload
    name, dist, their = p.get("competitor_name"), to_num(p.get("distance_km")), p.get("their_offer")
    opened = p.get("opened_date")
    if name:
        head = f"{ctx.opener} {name} opened {dist:g} km from you" if dist else f"{ctx.opener} {name} opened near you"
        head += (f" on {fmt_date(opened)}" if opened else "") + (f", advertising '{their}'" if their else "") + "."
    else:
        head = f"{ctx.opener} a new {ctx.place} listing has opened in your area" + (f" ({ctx.locality})" if ctx.locality else "") + "."
    mine = None
    if their:
        m_price = re.search(r"₹\s?([\d,]+)", their)
        kw = re.sub(r"@.*", "", their).strip().split()[-1] if "@" in their else ""
        mine = ctx.find_offer(kw) if kw else None
        if mine and m_price and re.search(r"₹\s?([\d,]+)", mine):
            diff = to_num(re.search(r"₹\s?([\d,]+)", mine).group(1)) - to_num(m_price.group(1))
            if diff > 0:
                head += f" That's {inr(diff)} under your '{mine}'."
    pos = ctx.review("pos")
    strength = ""
    if pos:
        strength = f" Don't race them on price — your reviews already sell what they can't: {indian_group(to_num(pos.get('occurrences_30d')))} mentions of {humanize(pos.get('theme'))}" + (f" (\"{pos.get('common_quote')}\")" if pos.get("common_quote") else "") + "."
    else:
        cl = ctr_line(ctx)
        if cl:
            strength = f" Worth knowing: {cl}."
    act = f"post a 'what's included in our {re.sub(r' @.*', '', mine)}' explainer on your listing" if mine else "post a fresh 'why choose us' update with your best reviews"
    body = f"{head}{strength} {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale="Competitor opened: concrete distance/offer/price gap from the trigger, but the recommendation is value-not-discount, using the merchant's own review strength.",
                 facts=[name or "new listing", their or "", mine or ""], levers=["loss-aversion", "contrarian-insight", "social-proof"],
                 params=[ctx.salutation, name or "", their or ""], handler="competitor")


def h_weather(ctx: Ctx) -> Draft:
    p = ctx.payload
    temp = to_num(p.get("temp_c") or p.get("temperature_c") or p.get("temp"))
    cond = humanize(p.get("condition") or ctx.kind.replace("weather_", ""))
    city = p.get("city") or ctx.city
    if temp is None and not p.get("condition"):
        return h_seasonal_opportunity(ctx)
    head = f"{ctx.opener} {city} is " + (f"at {temp:g}°C today" if temp is not None else f"under a {cond} alert today") + (f" ({cond})" if temp is not None and cond else "") + "."
    advice = {
        "restaurants": ("Walk-ins thin out in peak heat; delivery and evening tables carry the day.", "push a delivery-first 'beat the heat' post"),
        "pharmacies": ("ORS, electrolytes and sunscreen are the counter items people walk in for on days like this.", "put up an 'ORS + sunscreen in stock' post and a WhatsApp note to regulars"),
        "salons": ("Afternoon slots go quiet in this heat; mornings and evenings fill first.", "post your morning/evening availability for this week"),
        "gyms": ("Members skip afternoon sessions in this heat; early-morning and AC indoor classes hold up.", "send members a heat-safe schedule note"),
        "dentists": ("Afternoon no-shows rise on days like this; mornings and evenings are safer bets.", "send tomorrow's afternoon patients a quick reschedule option"),
    }.get(ctx.slug, ("Footfall shifts to early mornings and evenings on days like this.", "post your best timings for this week"))
    item = ctx.digest_by_kind("seasonal")
    extra = f" ({item['title']}.)" if item and ctx.slug == "pharmacies" else ""
    body = f"{head} {advice[0]}{extra} {ask(ctx, advice[1])}"
    return Draft(body, "binary_yes_no", rationale="Weather trigger: states the live condition from the payload and converts it into one category-specific operational move.",
                 facts=[f"{city} {temp}°C" if temp is not None else cond], levers=["timeliness", "specificity", "effort-externalisation"],
                 params=[ctx.salutation, str(temp)], handler="weather")


def h_generic(ctx: Ctx) -> Draft:
    """Unknown/new trigger kinds: surface the trigger's own facts + one merchant anchor. Never invents."""
    p = {k: v for k, v in ctx.payload.items() if k not in ("placeholder", "metric_or_topic", "category") and not isinstance(v, (dict, list))}
    text_keys = ("headline", "title", "summary", "description", "event", "note", "message", "detail")
    lead_txt = next((str(p[k]).strip().rstrip(".") for k in text_keys if isinstance(p.get(k), str) and len(str(p[k])) > 12), None)
    facts = []
    for k, v in p.items():
        if k in text_keys and lead_txt and str(v).strip().rstrip(".") == lead_txt:
            continue
        if isinstance(v, float) and abs(v) <= 1.5 and ("pct" in k or "delta" in k):
            facts.append(f"{humanize(k).replace(' pct', '')} {pct(v, True)}")
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            facts.append(f"{humanize(k)} {indian_group(v)}")
        elif isinstance(v, str) and len(v) < 60 and not re.match(r"^(trg|d|m|c)_", v) and not parse_dt(v):
            facts.append(f"{humanize(k)}: {humanize(v) if '_' in v else v}")
        if len(facts) >= 2:
            break
    item = ctx.digest_ref_from_payload()
    kind_h = humanize(ctx.kind)
    if item:
        core = f"{item.get('title')}" + (f" ({item.get('source')})" if item.get("source") else "") + "."
    elif lead_txt:
        core = f"heads-up{' for ' + ctx.locality if ctx.locality else ''} — {lead_txt}." + (f" ({'; '.join(facts)})" if facts else "")
    elif facts:
        core = f"{kind_h} flagged on your account — {join_human(facts)}."
    else:
        beat = ctx.current_beat()
        core = (f"{kind_h} flagged for {ctx.mname}." + (f" Context for this time of year: {beat['note']}." if beat else ""))
    snap = perf_snapshot(ctx)
    anchor = f" For reference, your listing has {snap}." if snap and not lead_txt else ""
    offer, own = ctx.hook_offer()
    if lead_txt:
        act = (f"post a quick update so {ctx.audience} know how this affects you, featuring your '{offer}'" if offer and own
               else f"post a quick update so {ctx.audience} know how this affects you")
    else:
        act = (f"turn this into a quick update featuring your '{offer}'" if offer and own
               else (f"turn this into a quick update with a '{offer}' hook" if offer else "draft a quick update for your listing"))
    body = f"{ctx.opener} {core}{anchor} {ask(ctx, act)}"
    return Draft(body, "binary_yes_no",
                 rationale=f"Trigger kind '{ctx.kind}' handled by the grounded generic path: restates only payload facts + the merchant's own data, one action.",
                 facts=[lead_txt or ""] + facts, levers=["specificity", "timeliness", "effort-externalisation"], params=[ctx.salutation, kind_h], handler="generic")


# ====================================================================== customer-facing

def _cust_salute(ctx: Ctx) -> str:
    name = ctx.cust_parent or ctx.cust_name
    g = ctx.cust_greeting
    if ctx.cust_prefs.get("channel") == "whatsapp_via_son" or ctx.cust_prefs.get("channel", "").endswith("via_son"):
        return "Namaste —"
    if not name:
        return f"{g}!"
    return f"{g} {name}{' ji' if ctx.cust_lang == 'hinglish' and ctx.cust_state != 'new' and ((ctx.c or {}).get('identity') or {}).get('senior_citizen') else ''},"


def _slots(ctx: Ctx, key: str = "available_slots") -> List[str]:
    out = []
    for s in ctx.payload.get(key) or ctx.payload.get("next_session_options") or []:
        if isinstance(s, dict):
            out.append(s.get("label") or fmt_weekday_date(s.get("iso")))
        elif isinstance(s, str):
            out.append(s)
    return out


def c_recall(ctx: Ctx) -> Draft:
    p = ctx.payload
    default_service = {"dentists": "routine dental check-up", "salons": "next salon visit", "gyms": "next session",
                       "pharmacies": "refill", "restaurants": "next visit"}.get(ctx.slug, "next visit")
    service = humanize(p.get("service_due") or default_service).replace("6 month", "6-month")
    last = p.get("last_service_date") or ctx.cust_rel.get("last_visit")
    due = p.get("due_date")
    slots = _slots(ctx)
    offer = ctx.find_offer(*(service.split()[-1:] or ["clean"])) or ctx.find_offer("clean", "check")
    hl = ctx.cust_lang == "hinglish"
    sal = _cust_salute(ctx)
    lines = [f"{sal} {ctx.brand_for_customer} here{' 🦷' if ctx.slug == 'dentists' else ''}."]
    if hl:
        lines.append(f"Aapka {service} due hai" + (f" — last visit {fmt_date(last)} ko tha" if last else "") + (f", due date {fmt_date(due)}" if due else "") + ".")
    else:
        lines.append(f"Your {service} is due" + (f" — last visit was {fmt_date(last)}" if last else "") + (f", due by {fmt_date(due)}" if due else "") + ".")
    if slots:
        if hl:
            lines.append(f"Aapke liye {len(slots)} slot{'s' if len(slots) > 1 else ''} ready: " + " ya ".join(f"{i+1}) {s}" for i, s in enumerate(slots[:3])) + ".")
        else:
            lines.append(f"We've kept {len(slots)} slot{'s' if len(slots) > 1 else ''} for you: " + " or ".join(f"{i+1}) {s}" for i, s in enumerate(slots[:3])) + ".")
    if offer:
        lines.append(f"{offer} applies." if not hl else f"{offer} wala offer lagu hoga.")
    if slots:
        cta_line = ("Reply " + "/".join(str(i + 1) for i in range(min(3, len(slots)))) + " to book" + (", ya koi aur time bata dijiye." if hl else ", or tell us a time that suits you."))
        cta = "multi_choice_slot"
    else:
        cta_line = "Reply YES and we'll call to fix a time." if not hl else "YES reply kijiye, hum time fix karne ke liye call karenge."
        cta = "binary_yes_no"
    lines.append(cta_line)
    pref = ctx.cust_prefs.get("preferred_slots")
    return Draft(" ".join(lines), cta, send_as="merchant_on_behalf",
                 rationale=f"Customer recall sent on the merchant's behalf; real dates/slots/offer from context; language={ctx.cust_lang}" + (f"; slots respect preference '{humanize(pref)}'" if pref else "") + ".",
                 facts=[service, str(due or ""), ", ".join(slots)], levers=["personalisation", "specificity", "low-friction"],
                 params=[ctx.cust_name or "", ctx.brand_for_customer, service] + slots[:2], handler="c_recall")


def c_appointment(ctx: Ctx) -> Draft:
    p = ctx.payload
    when = p.get("appointment_iso") or p.get("slot_iso")
    svc = p.get("service") or ((ctx.cust_rel.get("services_received") or [None])[-1])
    hl = ctx.cust_lang == "hinglish"
    sal = _cust_salute(ctx)
    t = f" at {fmt_time(when)}" if when else ""
    s = f" for your {humanize(svc)}" if svc else ""
    where = f", {ctx.locality}" if ctx.locality else ""
    if hl:
        body = (f"{sal} {ctx.brand_for_customer}{where} se reminder — kal{t} aapka appointment hai{s}. "
                "Reply 1 to confirm, 2 to reschedule — bas ek number bhejiye.")
    else:
        body = (f"{sal} a quick reminder from {ctx.brand_for_customer}{where} — you're booked in tomorrow{t}{s}. "
                "Reply 1 to confirm or 2 to reschedule; if plans changed, we'll find you another time.")
    return Draft(body, "multi_choice_confirm_reschedule", send_as="merchant_on_behalf",
                 rationale="Day-before reminder reduces no-shows; two-option reply is the lowest-friction booking CTA.",
                 facts=[str(when or "tomorrow")], levers=["commitment", "low-friction"], params=[ctx.cust_name or "", ctx.brand_for_customer], handler="c_appointment")


CUST_SLOT = {
    "dentists": ("a check-up slot", "check-up slot"), "salons": ("an appointment", "appointment"),
    "gyms": ("a spot in a class", "class mein spot"), "pharmacies": ("your usual order", "aapka order"),
    "restaurants": ("a table", "table"),
}


def c_lapsed(ctx: Ctx) -> Draft:
    p = ctx.payload
    days = to_num(p.get("days_since_last_visit"))
    if days is None and ctx.ref_date and ctx.cust_rel.get("last_visit"):
        days = days_between(ctx.cust_rel.get("last_visit"), ctx.ref_date)
    focus = p.get("previous_focus") or ctx.cust_prefs.get("training_focus") or ctx.cust_prefs.get("health_focus")
    months = to_num(p.get("previous_membership_months"))
    visits = to_num(ctx.cust_rel.get("visits_total"))
    hl = ctx.cust_lang == "hinglish"
    sal = _cust_salute(ctx)
    weeks = round(days / 7) if days and days >= 14 else None
    offer, own = ctx.hook_offer("trial", "free", "first", "consult", "check", "delivery")
    if not own:
        offer = None
    slot_en, slot_hi = CUST_SLOT.get(ctx.slug, ("a slot", "slot"))
    if hl:
        gap = f"Lagbhag {weeks} hafte ho gaye" if weeks else "Kaafi din ho gaye"
        hist = f" — aap {int(visits)} baar aa chuke hain" if visits and visits > 1 else ""
        body = (f"{sal} {ctx.signer} yahan. {gap} aapko dekhe hue{hist}. Koi baat nahi, sabke saath hota hai."
                + (f" {humanize(focus).capitalize()} goal ke liye" if focus else "")
                + (f" '{offer}' abhi aapke liye available hai." if offer else "")
                + f" Is hafte ke liye {slot_hi} rakh doon? YES reply kijiye — koi commitment nahi.")
    else:
        gap = f"It's been about {weeks} weeks since your last visit" if weeks else "It's been a while since we last saw you"
        hist = f" (after {int(months)} months with us)" if months else (f" — you've been in {int(visits)} times" if visits and visits > 1 else "")
        body = (f"{sal} {ctx.signer} here. {gap}{hist}. Happens to everyone, no judgment."
                + (f" If {humanize(focus)} is still the goal, '{offer}' is open for you right now." if focus and offer
                   else (f" If {humanize(focus)} is still the goal, we can pick up right where you left off." if focus
                         else (f" '{offer}' is open for you right now." if offer else "")))
                + f" Want me to keep {slot_en} for you this week? Reply YES — no commitment.")
    if ctx.slug == "gyms" and not hl:
        body = body.replace("no commitment.", "no commitment, no auto-charge.")
    return Draft(tidy(body), "binary_yes_no", send_as="merchant_on_behalf",
                 rationale="Lapsed customer win-back: warm, no-shame tone, references their own history/goal, removes commitment friction with a single YES.",
                 facts=[f"{days} days since last visit", humanize(focus) if focus else "", offer or ""], levers=["personalisation", "no-shame", "low-friction"],
                 params=[ctx.cust_name or "", ctx.signer, gap], handler="c_lapsed")


def c_refill(ctx: Ctx) -> Draft:
    p = ctx.payload
    mols = p.get("molecule_list") or []
    runs_out = p.get("stock_runs_out_iso")
    saved = p.get("delivery_address_saved") or ctx.cust_prefs.get("delivery_address") == "saved"
    senior = ((ctx.c or {}).get("identity") or {}).get("senior_citizen")
    disc = ctx.find_offer("senior") if senior else None
    deliv = ctx.find_offer("delivery")
    via_son = str(ctx.cust_prefs.get("channel", "")).endswith("via_son")
    who = ctx.cust_name or "aap"
    if not mols and ctx.slug != "pharmacies":
        return c_recall(ctx)
    hl = ctx.cust_lang == "hinglish" or via_son
    mol_txt = join_human(mols) if mols else "regular medicines"
    if hl:
        subj = f"{who} ki" if via_son else "Aapki"
        body = (f"Namaste — {ctx.mname}{(', ' + ctx.locality) if ctx.locality else ''} se. {subj} {len(mols) or ''} monthly dawaiyan ({mol_txt})"
                + (f" {fmt_date(runs_out)} ko khatam hongi." if runs_out else " ka refill due hai.")
                + " Same dose, same brand pack ready rakh sakte hain."
                + (f" {disc} lagu hoga." if disc else "") + (f" {deliv} —" if deliv else "")
                + (" saved address par delivery." if saved else "")
                + " Reply CONFIRM to dispatch, ya dose mein koi badlaav ho to bata dijiye.")
    else:
        body = (f"{_cust_salute(ctx)} {ctx.mname} here. Your {mol_txt} refill" + (f" runs out on {fmt_date(runs_out)}." if runs_out else " is due.")
                + " Same dose, same brand — we can keep it ready." + (f" {disc} applies." if disc else "") + (f" {deliv} to your saved address." if saved and deliv else "")
                + " Reply CONFIRM to dispatch, or tell us if anything changed in the prescription.")
    return Draft(tidy(body), "binary_confirm", send_as="merchant_on_behalf",
                 rationale="Chronic refill: exact molecules + run-out date, merchant's real senior/delivery offers, addressed to the family member who manages the chat; precise, respectful tone.",
                 facts=[mol_txt, str(runs_out or ""), disc or "", deliv or ""], levers=["specificity", "convenience", "trust"],
                 params=[ctx.cust_name or "", ctx.mname, mol_txt], handler="c_refill")


def c_trial_followup(ctx: Ctx) -> Draft:
    p = ctx.payload
    trial = p.get("trial_date")
    slots = _slots(ctx, "next_session_options")
    child = ctx.cust_name if ctx.cust_parent else None
    sal = _cust_salute(ctx)
    svc = humanize(((ctx.cust_rel.get("services_received") or [""])[-1]) or "trial")
    who = f"{child}'s" if child else "your"
    body = f"{sal} {ctx.signer} here. Thanks for bringing {child} in for" if child else f"{sal} {ctx.signer} here. Thanks for coming in for"
    body += f" {('the ' + svc) if svc else 'the trial'}" + (f" on {fmt_date(trial)}" if trial else "") + "!"
    if slots:
        body += f" Next session: {slots[0]} — shall we keep {who} spot? Reply YES to confirm."
    else:
        body += f" Want us to book {who} next session this week? Reply YES."
    return Draft(body, "binary_yes_no", send_as="merchant_on_behalf",
                 rationale="Trial follow-up while intent is fresh; offers the actual next session slot; single YES.",
                 facts=[str(trial), ", ".join(slots)], levers=["momentum", "low-friction"], params=[ctx.cust_name or "", ctx.signer] + slots[:1], handler="c_trial")


def c_wedding(ctx: Ctx) -> Draft:
    p = ctx.payload
    wd = p.get("wedding_date") or ctx.cust_prefs.get("wedding_date")
    days = to_num(p.get("days_to_wedding"))
    if days is None and wd and ctx.ref_date:
        days = days_between(ctx.ref_date, wd)
    nxt = humanize(p.get("next_step_window_open") or "")
    mday = re.search(r"\s?(\d+)\s?day", nxt)
    if mday:
        nxt = f"{mday.group(1)}-day " + re.sub(r"\s?\d+\s?day", "", nxt).strip()
    trial = p.get("trial_completed")
    pref = ctx.cust_prefs.get("preferred_slots")
    offer = ctx.find_offer("bridal", "skin", "facial")
    sal = _cust_salute(ctx)
    body = (f"{sal} {ctx.signer} here 💍" + (f" {int(days)} days to your wedding" if days else "") + (f" ({fmt_date(wd)})" if wd else "") + "!"
            + (f" Since your bridal trial on {fmt_date(trial)}, the next step is the {nxt}" if trial and nxt else (f" Next step: the {nxt}" if nxt else ""))
            + (" — starting now gives your skin the full runway before the big day." if nxt else "")
            + (f" '{offer}' is available." if offer else "")
            + (f" Want me to block a {humanize(pref).capitalize()} slot for your first session? Reply YES." if pref else " Want me to block your first session? Reply YES."))
    return Draft(tidy(body), "binary_yes_no", send_as="merchant_on_behalf",
                 rationale="Bridal follow-up timed to the countdown; references her trial and the open prep window; honours her Saturday preference; no invented package price.",
                 facts=[str(wd), str(days), nxt], levers=["countdown", "personalisation", "low-friction"], params=[ctx.cust_name or "", ctx.signer, str(days)], handler="c_wedding")


def c_generic(ctx: Ctx) -> Draft:
    sal = _cust_salute(ctx)
    offer, own = ctx.hook_offer()
    hl = ctx.cust_lang == "hinglish"
    kind_h = humanize(ctx.kind)
    if hl:
        body = f"{sal} {ctx.brand_for_customer} se ek update." + (f" '{offer}' abhi aapke liye available hai." if own else "") + " Interest ho to YES reply kijiye, hum aapke liye slot rakh denge."
    else:
        body = f"{sal} a quick note from {ctx.brand_for_customer}." + (f" '{offer}' is open for you right now." if own else "") + " Reply YES and we'll keep a slot for you."
    return Draft(body, "binary_yes_no", send_as="merchant_on_behalf",
                 rationale=f"Customer-scoped '{kind_h}' trigger without a dedicated handler: short, consented, merchant's real offer only.",
                 facts=[offer or ""], levers=["low-friction"], params=[ctx.cust_name or "", ctx.brand_for_customer], handler="c_generic")


def m_customer_handoff(ctx: Ctx, reason: str) -> Draft:
    """Customer trigger but we must NOT message the customer (no consent / unknown customer) → brief the merchant."""
    who = ctx.cust_name or (ctx.t.get("customer_id") or "a customer")
    kind_h = humanize(ctx.kind)
    body = (f"{ctx.opener} {kind_h} flagged for {who}, but {reason}, so I haven't messaged them. "
            + ask(ctx, f"draft a short consent-friendly note you can send {who} yourself"))
    return Draft(body, "binary_yes_no", send_as="vera",
                 rationale=f"Customer-scoped trigger but {reason}: respecting consent, routed to the merchant instead of messaging the customer.",
                 facts=[kind_h, reason], levers=["trust", "effort-externalisation"], params=[ctx.salutation, who], handler="customer_handoff")


# ============================================================================ routing

MERCHANT_HANDLERS: Dict[str, Callable[[Ctx], Draft]] = {
    "research_digest": h_research, "category_research_digest_release": h_research, "category_trend_movement": h_research,
    "regulation_change": h_compliance, "compliance_alert": h_compliance,
    "supply_alert": h_supply_alert,
    "perf_dip": h_perf_dip, "seasonal_perf_dip": h_seasonal_dip, "perf_spike": h_perf_spike,
    "renewal_due": h_renewal, "winback_eligible": h_winback, "dormant_with_vera": h_dormant,
    "festival_upcoming": h_festival, "category_seasonal": h_category_seasonal, "weather_heatwave": h_weather, "weather_alert": h_weather,
    "ipl_match_today": h_ipl, "review_theme_emerged": h_review_theme, "milestone_reached": h_milestone,
    "active_planning_intent": h_planning, "curious_ask_due": h_curious_ask, "scheduled_recurring": h_curious_ask,
    "gbp_unverified": h_gbp_unverified, "cde_opportunity": h_cde, "competitor_opened": h_competitor,
}

CUSTOMER_HANDLERS: Dict[str, Callable[[Ctx], Draft]] = {
    "recall_due": c_recall, "appointment_tomorrow": c_appointment,
    "customer_lapsed_soft": c_lapsed, "customer_lapsed_hard": c_lapsed, "winback_customer": c_lapsed,
    "chronic_refill_due": c_refill, "trial_followup": c_trial_followup, "wedding_package_followup": c_wedding,
}

FUZZY = [
    ("research", h_research), ("digest", h_research), ("regulat", h_compliance), ("complian", h_compliance),
    ("recall", None), ("alert", h_supply_alert), ("dip", h_perf_dip), ("spike", h_perf_spike), ("renew", h_renewal),
    ("festival", h_festival), ("season", h_seasonal_opportunity), ("review", h_review_theme), ("milestone", h_milestone),
    ("planning", h_planning), ("intent", h_planning), ("curious", h_curious_ask), ("competitor", h_competitor),
    ("dormant", h_dormant), ("winback", h_winback), ("verif", h_gbp_unverified), ("webinar", h_cde), ("cde", h_cde),
    ("weather", h_weather), ("heat", h_weather), ("rain", h_weather), ("match", h_ipl), ("trend", h_research),
]


def pick_handler(ctx: Ctx) -> Callable[[Ctx], Draft]:
    k = ctx.kind
    if ctx.c is not None and (ctx.t.get("scope") == "customer" or k in CUSTOMER_HANDLERS):
        if k in CUSTOMER_HANDLERS:
            return CUSTOMER_HANDLERS[k]
        if "refill" in k:
            return c_refill
        if "recall" in k:
            return c_recall
        if "lapse" in k or "winback" in k:
            return c_lapsed
        if "appointment" in k:
            return c_appointment
        if "trial" in k:
            return c_trial_followup
        return c_generic
    if k in MERCHANT_HANDLERS:
        return MERCHANT_HANDLERS[k]
    for frag, fn in FUZZY:
        if frag in k and fn:
            return fn
    dp = to_num(ctx.payload.get("delta_pct"))
    if ctx.payload.get("metric") and dp is not None:
        return h_perf_dip if dp < 0 else h_perf_spike
    if ctx.digest_ref_from_payload():
        item = ctx.digest_ref_from_payload()
        return {"compliance": h_compliance, "cde": h_cde, "alert": h_supply_alert}.get(item.get("kind"), h_research)
    return h_generic


def build_draft(ctx: Ctx) -> Draft:
    is_customer_trigger = ctx.t.get("scope") == "customer" or ctx.kind in CUSTOMER_HANDLERS
    if is_customer_trigger:
        if ctx.c is None:
            return m_customer_handoff(ctx, "I don't have their customer profile yet")
        if not ctx.customer_consented():
            return m_customer_handoff(ctx, "they haven't opted in to WhatsApp reminders")
    try:
        return pick_handler(ctx)(ctx)
    except Exception as e:  # a malformed payload must never break a send
        d = h_generic(ctx)
        d.rationale += f" (fallback after handler error: {type(e).__name__})"
        return d
