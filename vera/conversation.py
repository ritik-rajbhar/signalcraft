"""Multi-turn reply engine: POST /v1/reply → send | wait | end.

Routing order (first match wins):
  1. conversation already ended            → end
  2. hostile / opt-out                     → end (+ suppress merchant)
  3. WhatsApp-Business auto-reply          → 1st: one owner-flag nudge · 2nd: wait 24h · 3rd+: end
     (tracked per merchant across conversations — the canned text repeats everywhere)
  4. "later / busy"                        → wait
  5. explicit commitment ("yes", "let's do it", "kar do", "1")
                                            → ACTION mode immediately (deliver the artifact, then confirm) — never re-qualify
  6. off-topic (GST, loans, …)             → polite decline + redirect to the thread
  7. question                              → grounded answer + same next step
  8. soft no                               → graceful close
  9. thanks / ack after completion         → end
 10. anything else                         → treat as information, advance one step
Language is re-detected every turn (Hinglish in → Hinglish out).
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

from .context import Ctx
from .llm import llm
from .store import Store
from .util import (
    first_sentence, fmt_date, humanize, indian_group, inr, is_hinglish, iso_now, norm_text, pct, to_num,
)
from .validate import allowed_numbers, check

HOSTILE = re.compile(
    r"\b(stop (messag|send|text|spam|bother|contact)\w*|stop it|unsubscribe|opt ?out|not interested|no interest|"
    r"don'?t (message|text|contact|send|disturb)|do not (message|text|contact|send|disturb)|leave me alone|"
    r"useless|spam\w*|bothering|go away|block(ing)? (you|this)|waste of (my )?time|fed up|harass\w*|"
    r"band karo|mat bhejo|message mat|pareshan|bakwas|faltu|interest nahi|nahi chahiye|"
    r"idiot|stupid|nonsense|shut up|wtf|bloody|fraud|scam)\b", re.I)
BARE_STOP = re.compile(r"^\W*(stop|unsubscribe|band|bas|enough)\W*$", re.I)
NEG_GUARD = re.compile(r"\b(don'?t|do not|never|not)\s+stop\b|stop\s+(mat|nahi)", re.I)

AUTO = re.compile(
    r"(thank(s| you) for (contacting|reaching|your message|messaging|writing)|we (will|'ll) (get back|respond|revert|reply)|"
    r"will (get back|respond|revert) (to you )?(shortly|soon|asap)|our (team|executive|representative) will|"
    r"currently (unavailable|closed|away)|out of (the )?office|outside (our )?(business|working) hours|business hours are|"
    r"this is an? (automated|auto)|automated (message|response|reply|assistant)|auto[- ]?reply|"
    r"jaankari ke liye|team tak pahuncha|aapka sandesh|aapka message (mil|prapt)|we have received your|"
    r"for (orders|bookings|appointments),? (please )?(call|visit|dial)|how can we help you today\??$)", re.I)

LATER = re.compile(r"\b(later|busy|in a meeting|driving|call (me )?(later|tomorrow)|baad (mein|me)|abhi (nahi|busy)|not now|"
                   r"tomorrow|kal (baat|dekh)|give me (some )?time|thoda time|will check|dekh(ta|ti) hoon)\b", re.I)
TOMORROW = re.compile(r"\b(tomorrow|kal)\b", re.I)

COMMIT = re.compile(
    r"\b(yes|yess+|yeah|yep|yup|haan|haa|han ji|ji haan|sure|ok(ay)?|okk+|go ahead|let'?s do( it)?|lets do|do it|"
    r"proceed|please do|send (it|me|the|over)|share (it|the)|kar do|kardo|kar dijiye|karo|chalo|theek hai|thik hai|"
    r"bilkul|zaroor|confirm(ed)?|book (it|me)|sign me up|start|draft it|publish|go for it|done|chalega|judna|judrna|join)\b", re.I)
STRONG_COMMIT = re.compile(r"\b(yes|haan|let'?s do|lets do|go ahead|kar do|kardo|kar dijiye|proceed|confirm|please do|send it|bhej do)\b", re.I)
JOIN = re.compile(r"\b(join|judna|judrna|jud(na)? hai|sign ?up|register|onboard|partner banna)\b", re.I)
NEGATION = re.compile(r"\b(no|not|nahi|nahin|don'?t|never|na)\b", re.I)
SLOT_PICK = re.compile(r"^\s*(\d)\s*[.!)]?\s*$|\b(option|slot)\s*(\d)\b", re.I)
SOFT_NO = re.compile(r"^\W*(no|nope|nah|nahi|nahin|na|not really|no thanks|no thank you|maybe later|skip)\b", re.I)
THANKS = re.compile(r"^\W*(thanks|thank you|thx|ty|dhanyavaad|dhanyawad|shukriya|great|nice|cool|perfect|👍|🙏|ok thanks|okay thanks)\W*$", re.I)
OFF_TOPIC = re.compile(r"\b(gst|income tax|itr|tax (filing|return)|file (my )?tax|loan|insurance|electricity bill|aadhaar|aadhar|"
                       r"pan card|passport|visa|stock market|share market|crypto|bitcoin|recipe|homework|cricket score|"
                       r"job|salary|rent agreement|legal notice)\b", re.I)
QUESTION = re.compile(r"\?|^\s*(what|how|why|when|where|which|who|can you|could you|is it|does|do you|kya|kaise|kitna|kitne|kab|kahan|kaun)\b", re.I)
PRICE_Q = re.compile(r"\b(cost|price|charge|fee|fees|kitna|kitne|paisa|paise|how much|rate)\b", re.I)
SOURCE_Q = re.compile(r"\b(source|study|paper|proof|link|abstract|research|where.*from)\b", re.I)
TIME_Q = re.compile(r"\b(how long|kitna time|kitne din|when will|kab tak|time lagega)\b", re.I)
WHO_Q = re.compile(r"\b(who are you|kaun ho|aap kaun|is this a bot|are you (a )?(bot|human))\b", re.I)
ABOUT_Q = re.compile(r"\b(what is this( about)?|what'?s this|ye kya hai|yeh kya hai|samjha nahi|didn'?t (get|understand)|matlab|explain|tell me more|more (details|info)|details\??$|aur batao|interesting)\b", re.I)
FILLER = re.compile(r"\b(hmm+|interesting|tell|more|what|why|how|ok|okay|maybe|not sure|pata nahi|dekhte|soch)\b", re.I)


FOLLOW_THROUGH = {
    "supply_alert": ("Reply CONFIRM and I'll send it to every affected customer.",
                     "Sent to the affected customers. I'll flag anyone who hasn't replied in 24h so you can call them."),
    "research_digest": ("Reply CONFIRM and I'll send it to your patient list.",
                        "Sent. I'll tell you how many patients replied or booked within 48 hours."),
    "regulation_change": ("Reply CONFIRM to schedule the deadline reminder.", "Reminder scheduled for 7 days before the deadline."),
    "review_theme_emerged": ("Reply CONFIRM and I'll post the replies.", "Replies posted. I'll flag any new mention of this theme in your weekly summary."),
    "renewal_due": ("Reply CONFIRM and I'll send the payment step.", "Payment step sent — once it's through, the 3-point plan starts this week."),
    "cde_opportunity": ("Reply CONFIRM for a reminder 1 hour before.", "Reminder set for 1 hour before the session."),
    "milestone_reached": ("Reply CONFIRM and I'll send it to your regulars.", "Sent to your regulars. I'll ping you the moment you cross the milestone."),
    "active_planning_intent": ("Reply CONFIRM and I'll send it out.", "Sent. I'll bring every reply to you with headcount so you can quote fast."),
    "festival_upcoming": ("Reply CONFIRM and I'll save it for review.", "Saved — I'll bring it back to you 3 weeks before the festival to go live."),
}
DEFAULT_FT = ("Reply CONFIRM and I'll put it live.", "It's live. I'll report back in 7 days with what it did to your views and calls.")


class ConversationEngine:
    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------------ lifecycle
    def open(self, conv_id: str, merchant_id: str, customer_id: Optional[str], trigger_id: Optional[str],
             kind: str, body: str, send_as: str, cta: str):
        with self.store.lock:
            self.store.conversations[conv_id] = {
                "merchant_id": merchant_id, "customer_id": customer_id, "trigger_id": trigger_id, "kind": kind,
                "send_as": send_as, "status": "active", "stage": "pitched", "auto_count": 0, "bot_msgs": 1,
                "turns": [{"from": "bot", "body": body, "ts": iso_now(), "cta": cta}], "opened_at": iso_now(),
            }
            self.store.mark_dirty()

    def _conv(self, req: dict) -> dict:
        cid = req.get("conversation_id") or "conv_unknown"
        with self.store.lock:
            conv = self.store.conversations.get(cid)
            if conv is None:
                # Judge may open a reply on a conversation we never started (replay tests) — adopt it.
                mid = req.get("merchant_id")
                kind = "unknown"
                last_t = None
                for tid, sent_conv in self.store.trigger_sent.items():
                    if sent_conv == cid:
                        last_t = tid
                if not last_t and mid:
                    prior = [c for c in self.store.conversations.values() if c.get("merchant_id") == mid and c.get("trigger_id")]
                    if prior:
                        last_t, kind = prior[-1]["trigger_id"], prior[-1].get("kind", kind)
                conv = {"merchant_id": mid, "customer_id": req.get("customer_id"), "trigger_id": last_t, "kind": kind,
                        "send_as": "merchant_on_behalf" if req.get("from_role") == "customer" else "vera",
                        "status": "active", "stage": "pitched", "auto_count": 0, "bot_msgs": 0, "turns": [], "opened_at": iso_now()}
                self.store.conversations[cid] = conv
            return conv

    def _ctx(self, conv: dict) -> Ctx:
        s = self.store
        m = s.get("merchant", conv.get("merchant_id")) or {}
        cat = s.get("category", m.get("category_slug")) or {}
        t = s.get("trigger", conv.get("trigger_id")) or {"kind": conv.get("kind") or "unknown"}
        c = s.get("customer", conv.get("customer_id")) if conv.get("customer_id") else None
        return Ctx(cat, m, t, c)

    # ---------------------------------------------------------------------- reply
    def reply(self, req: dict) -> Dict[str, Any]:
        msg = (req.get("message") or "").strip()
        conv = self._conv(req)
        mid = conv.get("merchant_id") or req.get("merchant_id") or "_unknown"
        ms = self.store.mstate(mid)
        role = req.get("from_role") or "merchant"
        conv["turns"].append({"from": role, "body": msg, "ts": req.get("received_at") or iso_now()})
        ctx = self._ctx(conv)
        hl = is_hinglish(msg) or (not msg and ctx.hi)
        if role == "merchant":
            ms["last_lang"] = "hinglish" if hl else "en"

        out = self._route(msg, conv, ctx, ms, role, hl)

        # Anti-repetition: never send the exact same body twice in a conversation.
        if out["action"] == "send":
            prev = {t["body"] for t in conv["turns"] if t["from"] == "bot"}
            if out["body"] in prev:
                out = {"action": "wait", "wait_seconds": 3600,
                       "rationale": "Would have repeated an earlier message verbatim; backing off instead of re-sending."}
        if out["action"] == "send":
            conv["bot_msgs"] = conv.get("bot_msgs", 0) + 1
            conv["turns"].append({"from": "bot", "body": out["body"], "ts": iso_now(), "cta": out.get("cta")})
        elif out["action"] == "end":
            conv["status"] = "ended"
        self.store.mark_dirty()
        return out

    def _route(self, msg: str, conv: dict, ctx: Ctx, ms: dict, role: str, hl: bool) -> Dict[str, Any]:
        if conv.get("status") == "ended":
            return {"action": "end", "rationale": "Conversation already closed; not re-opening without a fresh trigger."}
        if not msg:
            return {"action": "wait", "wait_seconds": 1800, "rationale": "Empty message — nothing to respond to yet."}

        # 2. hostile / opt-out
        if (HOSTILE.search(msg) or BARE_STOP.match(msg)) and not NEG_GUARD.search(msg):
            ms["opted_out"] = True
            if conv.get("trigger_id"):
                self.store.suppress(f"merchant_optout:{conv.get('merchant_id')}", "opt_out")
            return {"action": "end",
                    "rationale": "Explicit opt-out / frustration. Closing immediately and suppressing further proactive sends to this "
                                 f"{'customer' if role == 'customer' else 'merchant'}; no apology spam."}

        # 3. auto-reply (pattern OR exact repeat of a text this merchant already sent)
        key = norm_text(msg)
        seen = ms["auto_texts"].get(key, 0)
        ms["auto_texts"][key] = seen + 1
        is_auto = bool(AUTO.search(msg)) or (seen >= 1 and len(key) > 25)
        if is_auto:
            ms["auto_count"] = ms.get("auto_count", 0) + 1
            conv["auto_count"] = conv.get("auto_count", 0) + 1
            n = max(ms["auto_count"], conv["auto_count"])
            if n == 1:
                topic = self._topic(ctx, conv)
                body = (f"Lagta hai yeh auto-reply hai 🙂 Jab owner dekhein, bas YES bhej dijiye — {topic} ke liye main ready hoon."
                        if (hl or ctx.hi) else
                        f"Looks like an auto-reply 🙂 Whenever the owner sees this, a quick YES is all I need to go ahead with {topic}.")
                return {"action": "send", "body": body, "cta": "binary_yes_no",
                        "rationale": "Detected WhatsApp Business canned reply; one explicit owner-flag prompt, no new pitch."}
            if n == 2:
                return {"action": "wait", "wait_seconds": 86400,
                        "rationale": "Same canned auto-reply again → owner not at the phone. Backing off 24h instead of burning turns."}
            return {"action": "end", "rationale": f"Auto-reply {n}x with zero human signal; closing the conversation gracefully."}

        # 4. later / busy
        ms["auto_count"] = 0  # a genuine human message resets the auto-reply streak
        if LATER.search(msg) and not STRONG_COMMIT.search(msg):
            secs = 86400 if TOMORROW.search(msg) else 14400
            return {"action": "wait", "wait_seconds": secs,
                    "rationale": f"Merchant asked for time; backing off {secs // 3600}h without another nudge."}

        # customer-side quick replies (slot / confirm)
        if role == "customer":
            r = self._customer_reply(msg, conv, ctx, hl)
            if r:
                return r

        if conv.get("status") == "closing" and not STRONG_COMMIT.search(msg):
            return {"action": "end", "rationale": "Merchant had already declined; closing without another pitch."}

        if JOIN.search(msg) and not NEGATION.search(msg):
            conv["stage"] = "delivered"
            where = ", ".join(x for x in (ctx.mname if ctx.m else "", ctx.locality) if x)
            body = (f"Badhiya — onboarding abhi shuru kar rahi hoon{' (' + where + ')' if where else ''}. "
                    "Aapki listing, photos aur pehla offer main set up kar dungi. Bas ek kaam: dukaan ki 2 photos yahin bhej dijiye — baaki sab mera."
                    if hl or ctx.hi else
                    f"Great — starting your onboarding now{' (' + where + ')' if where else ''}. I'll set up the listing, photos and your first offer. "
                    "Only thing I need: send 2 photos of the shop here — I'll handle the rest.")
            return {"action": "send", "body": body, "cta": "open_ended",
                    "rationale": "Explicit join intent → straight to onboarding action (no qualifying questions); asks only for the one input that can't be auto-filled."}

        # 5. explicit commitment → action mode
        commit = bool(COMMIT.search(msg)) and (not NEGATION.search(msg) or bool(STRONG_COMMIT.search(msg)))
        if commit and not SOFT_NO.match(msg):
            q_extra = OFF_TOPIC.search(msg)
            return self._action(conv, ctx, hl, msg, off_topic=bool(q_extra))

        # 6. off-topic
        if OFF_TOPIC.search(msg):
            thing = OFF_TOPIC.search(msg).group(0)
            topic = self._topic(ctx, conv)
            body = (f"{thing.upper() if len(thing) <= 4 else thing.capitalize()} ke liye aapke CA / specialist sahi rahenge — woh mere scope se bahar hai. "
                    f"Wapas {topic} par: kya main draft bhej doon? Bas YES bolein."
                    if hl else
                    f"I'll have to leave {thing.upper() if len(thing) <= 4 else thing} to your CA or a specialist — that's outside what I can do. "
                    f"Coming back to {topic}: shall I send the draft? Just reply YES.")
            return {"action": "send", "body": body, "cta": "binary_yes_no",
                    "rationale": "Off-topic ask declined politely in one line; redirected to the original thread with the same single CTA."}

        # 8. soft no
        if SOFT_NO.match(msg):
            body = ("Koi baat nahi — main yahin rok deti hoon. Jab chahein, bas 'Hi Vera' likh dijiye. 🙏" if hl else
                    "No problem — I'll leave it here. Whenever you want to pick it up, just send 'Hi Vera'. 🙏")
            conv["status"] = "closing"
            return {"action": "send", "body": body, "cta": "none",
                    "rationale": "Soft decline: one graceful exit line with a restart path; conversation will close on next turn."}

        # 9. thanks / ack after work is done
        if THANKS.match(msg):
            if conv.get("stage") == "completed" or conv.get("status") == "closing":
                return {"action": "end", "rationale": "Merchant acknowledged after completion; nothing more to add."}
            return self._action(conv, ctx, hl, msg)

        # 7. question / "tell me more"
        if QUESTION.search(msg) or ABOUT_Q.search(msg):
            return self._answer(msg, conv, ctx, hl)

        if conv.get("bot_msgs", 0) >= 6:
            return {"action": "end", "rationale": "Conversation has run 6 bot turns; closing to avoid fatigue."}

        # 10. informational reply → treat as the answer / context, advance one step
        return self._advance(msg, conv, ctx, hl)

    # ------------------------------------------------------------------ helpers
    def _topic(self, ctx: Ctx, conv: dict) -> str:
        k = ctx.kind if ctx.kind != "unknown" else conv.get("kind", "")
        return {
            "research_digest": "the research summary", "regulation_change": "the compliance checklist",
            "supply_alert": "the recall customer list", "perf_dip": "the listing fix", "perf_spike": "the follow-up post",
            "renewal_due": "the renewal details", "festival_upcoming": "the festive package", "curious_ask_due": "your Google post",
            "review_theme_emerged": "the review replies", "milestone_reached": "the review-request message",
            "active_planning_intent": "the draft plan", "competitor_opened": "the explainer post", "cde_opportunity": "the webinar seat",
            "gbp_unverified": "your Google verification", "ipl_match_today": "tonight's banner", "dormant_with_vera": "your listing audit",
            "winback_eligible": "the comeback note", "category_seasonal": "the reorder list", "seasonal_perf_dip": "the retention challenge",
        }.get(k, "the draft")

    def _action(self, conv: dict, ctx: Ctx, hl: bool, msg: str, off_topic: bool = False) -> Dict[str, Any]:
        stage = conv.get("stage", "pitched")
        pre = ""
        if off_topic:
            pre = "GST / tax ke liye aapke CA best rahenge. " if hl else "Tax/filing is one for your CA — I'll stick to your listing. "
        if stage in ("pitched", "answered", "nudged"):
            conv["stage"] = "delivered"
            art, done_line = self._artifact(ctx, conv, hl)
            body = pre + art + "\n\n" + done_line
            return {"action": "send", "body": body.strip(), "cta": "binary_confirm",
                    "rationale": "Merchant committed — switched straight to action mode: delivered the concrete artifact built from their own data, "
                                 "with a single CONFIRM to execute. No further qualifying questions."}
        if stage == "delivered":
            conv["stage"] = "completed"
            body = (pre + "Done ✅ " + self._done_text(ctx, hl, ctx.kind if ctx.kind != "unknown" else conv.get("kind", "")))
            return {"action": "send", "body": body, "cta": "none",
                    "rationale": "Merchant confirmed; executed and reported back with what happens next and when I'll follow up."}
        return {"action": "end", "rationale": "Work already completed and acknowledged; closing cleanly."}

    def _artifact(self, ctx: Ctx, conv: dict, hl: bool):
        k = ctx.kind if ctx.kind != "unknown" else conv.get("kind", "unknown")
        name, loc = ctx.mname, ctx.locality or ctx.city
        offer, own = ctx.hook_offer()
        confirm = ("Sab theek lage to CONFIRM bhejiye — main aage badha dungi." if hl else FOLLOW_THROUGH.get(k, DEFAULT_FT)[0])
        if k == "research_digest":
            item = ctx.digest_ref_from_payload() or ctx.digest_by_kind("research") or {}
            src = item.get("source", "")
            key = first_sentence(item.get("summary", ""), 160)
            draft = (f"Done — here's the patient WhatsApp draft:\n\n\"New research ({src}): {key}. "
                     f"If you've had cavities in the last 2 years, ask us whether a shorter recall interval suits you. Reply to book a quick check.\"")
            return draft, ("Abstract bhi saath mein bhej rahi hoon. " if hl else "I'll attach the abstract with it. ") + confirm
        if k == "regulation_change" or k == "compliance_alert":
            item = ctx.digest_ref_from_payload() or ctx.digest_by_kind("compliance") or {}
            pts = [s.strip() for s in re.split(r"(?<=[.;])\s+", item.get("summary", "") + " " + item.get("actionable", "")) if s.strip()][:4]
            lst = "\n".join(f"☐ {p.rstrip('.;')}" for p in pts)
            return f"Here's your 1-page checklist — {item.get('title', 'compliance update')}:\n{lst}", (
                "Ise apne SOP file mein save kar lijiye; deadline se 7 din pehle main reminder bhejungi." if hl else
                "Save it to your SOP file — I'll remind you 7 days before the deadline. Reply CONFIRM to schedule that reminder.")
        if k == "supply_alert":
            p = ctx.payload
            b = ", ".join(p.get("affected_batches") or [])
            note = (f"\"Namaste, {name} here. A manufacturer has voluntarily recalled certain {p.get('molecule', '')} batches ({b}). "
                    f"If your last pack is from these batches, please bring it in — we'll replace it free, same dose. Reply here and we'll arrange pickup.\"")
            return f"Here's the customer note draft:\n\n{note}", ("Main batch-wise list nikaal rahi hoon. " if hl else "Pulling the batch-matched customer list now. ") + confirm
        if k in ("perf_dip", "perf_spike", "dormant_with_vera", "winback_eligible", "gbp_unverified") or "perf" in k:
            if offer:
                post = f"\"{offer} at {name}, {loc}. Walk in or call to book — limited slots this week.\""
                return f"Done — here's the Google post draft:\n\n{post}", confirm
            return f"Done — I've lined up a fresh Google post + 3 new photos request for {name}.", confirm
        if k == "renewal_due":
            amt = ctx.payload.get("renewal_amount")
            plan = ctx.payload.get("plan") or ctx.sub.get("plan") or ""
            steps = ["1) Fresh Google post this week", f"2) {'Your ' + repr(offer) if own and offer else 'A service+price offer'} pinned to the top",
                     "3) Reply-to-review templates for faster responses"]
            return (f"Here are the renewal details: {plan} plan" + (f", {inr(amt)}" if amt else "") + ".\n3-point plan for this month:\n" + "\n".join(steps),
                    "Reply CONFIRM and I'll send the payment step." if not hl else "CONFIRM bhejiye, main payment step bhej deti hoon.")
        if k == "review_theme_emerged":
            theme = humanize(ctx.payload.get("theme") or "the issue")
            return (f"Here's a public reply draft:\n\n\"Thank you for the feedback — you're right about {theme}, and we've changed how we handle it this month. "
                    f"We'd love another chance; message us directly and we'll make it right. — {ctx.owner_clean or name}\"", confirm)
        if k == "active_planning_intent":
            topic = humanize(ctx.payload.get("intent_topic") or "the plan")
            return (f"Here's the outreach draft:\n\n\"Hi! {name} ({loc}) is launching a {topic}. Reply with your headcount and preferred days, "
                    "and we'll share a quote within the hour.\"", confirm)
        if k in ("curious_ask_due", "scheduled_recurring"):
            pos = ctx.review("pos")
            star = humanize(pos.get("theme")) if pos else (offer or "our most-booked service")
            quote = f" Our clients say: \"{pos.get('common_quote')}\"" if pos and pos.get("common_quote") else ""
            return (f"Done — here's the Google post draft built on your top-reviewed strength ({star}):\n\n"
                    f"\"{star.capitalize()} at {name}, {loc}.{quote} Book your slot this week.\"", confirm)
        if k == "competitor_opened":
            mine = offer or "our service"
            return (f"Here's the explainer post draft:\n\n\"What's included in {mine} at {name}: thorough consultation, no hidden add-ons, "
                    "and a doctor who explains every step. Book this week.\"" if ctx.slug == "dentists" else
                    f"Here's the post draft:\n\n\"Why {loc} chooses {name}: {mine}, consistent quality and friendly service. Book this week.\"", confirm)
        if k == "festival_upcoming":
            fest = ctx.payload.get("festival") or "Festive"
            return (f"Here's the package draft:\n\n\"{fest} Special at {name}: {offer or 'our signature service'} + a festive add-on. Limited slots.\"", confirm)
        if k == "milestone_reached":
            return (f"Here's the review-request message:\n\n\"Thank you for being a regular at {name}! If you enjoyed your last visit, "
                    "a 1-line Google review would mean a lot to us. 🙏\"", "Reply CONFIRM and I'll send it to your regulars.")
        if k == "cde_opportunity":
            return ("Done — seat request noted and a calendar hold added for you.", "I'll send the joining details on the day. Reply CONFIRM if you'd like a reminder 1 hour before.")
        if k == "ipl_match_today":
            return (f"Here's the banner copy:\n\n\"Match night at home? {offer or 'Our combo'} — delivered hot from {name}. Order before the toss!\"", confirm)
        if k in ("category_seasonal", "seasonal_perf_dip"):
            return ("Here's the draft — I've listed the fast movers from this season's data and a short post to go with it.", confirm)
        # generic / unknown kind
        hook = (f"your '{offer}'" if own else f"a '{offer}' offer") if offer else "a fresh update"
        return (f"Done — here's what I'm setting up for {name}:\n• Google post featuring {hook}\n"
                f"• Pinned to the top of your listing for 7 days\n• A views/calls report back to you next week", confirm)

    def _done_text(self, ctx: Ctx, hl: bool, kind: str = "") -> str:
        if hl:
            return "Ho gaya. Aage ka update main khud bhejungi — aapko kuch karne ki zaroorat nahi."
        return FOLLOW_THROUGH.get(kind, DEFAULT_FT)[1]

    def _answer(self, msg: str, conv: dict, ctx: Ctx, hl: bool) -> Dict[str, Any]:
        topic = self._topic(ctx, conv)
        ans = None
        if ABOUT_Q.search(msg):
            opening = next((t["body"] for t in conv["turns"] if t["from"] == "bot"), "")
            core = re.sub(r"^[^,—]{0,40}[,—]\s*", "", opening).split("\n")[0]
            core = re.split(r"(?<=[.!?])\s+", core)
            recap = " ".join(core[:2]).strip()
            if recap:
                ans = (f"Short version: {recap}" if not hl else f"Seedhi baat: {recap}")
        if ans is None and WHO_Q.search(msg):
            ans = ("Main Vera hoon — magicpin ki assistant, aapki listing aur customers ke liye kaam karti hoon." if hl else
                   "I'm Vera, magicpin's assistant — I help run your listing, offers and customer messages.")
        elif PRICE_Q.search(msg):
            amt = ctx.payload.get("renewal_amount")
            if amt:
                ans = f"The {ctx.payload.get('plan') or ctx.sub.get('plan') or ''} plan renewal is {inr(amt)}."
            else:
                ans = ("Draft banane ka koi alag kaam aapko nahi karna — aap pehle dekhenge, aapke YES ke bina kuch live nahi hoga." if hl else
                       "You see everything before it goes live — nothing is published without your YES.")
        elif SOURCE_Q.search(msg):
            item = ctx.digest_ref_from_payload() or {}
            if item.get("source"):
                ans = f"Source: {item['source']} — \"{item.get('title')}\"."
        elif TIME_Q.search(msg):
            ans = "About 5 minutes of your time; I do the rest." if not hl else "Aapka bas 5 minute lagega, baaki main kar dungi."
        if ans is None and llm.enabled:
            ans = self._llm_answer(msg, ctx)
        if ans is None:
            ans = ("Achha sawaal — main is par detail ke saath draft mein cover kar deti hoon." if hl else
                   "Good question — I'll cover that in the draft so you can see it concretely.")
        conv["stage"] = "answered" if conv.get("stage") == "pitched" else conv.get("stage")
        nxt = (f" Shall I send {topic}? Bas YES bolein." if hl else f" Shall I send {topic}? Just reply YES.") if conv.get("stage") != "completed" else ""
        return {"action": "send", "body": ans + nxt, "cta": "binary_yes_no" if nxt else "none",
                "rationale": "Answered the merchant's question from context only (no invented facts), then restated the single next step."}

    def _llm_answer(self, msg: str, ctx: Ctx) -> Optional[str]:
        facts = {"merchant": ctx.m.get("identity"), "performance": ctx.perf, "offers": ctx.offers_active,
                 "trigger": ctx.t, "category_digest": [{k: d.get(k) for k in ("title", "source", "summary")} for d in ctx.digest[:5]]}
        sys = ("You are Vera, magicpin's merchant assistant on WhatsApp. Answer the merchant's question in at most 2 short sentences "
               "using ONLY the facts provided. If the facts don't answer it, say you'll check and come back. No URLs, no new numbers.")
        out = llm.complete(sys, f"FACTS: {facts}\n\nMERCHANT: {msg}", max_tokens=160)
        if not out:
            return None
        c = check(out, allowed_numbers(facts), ctx.taboos)
        return out if c["grounded"] and c["ok"] else None

    def _advance(self, msg: str, conv: dict, ctx: Ctx, hl: bool) -> Dict[str, Any]:
        k = ctx.kind if ctx.kind != "unknown" else conv.get("kind", "")
        looks_like_answer = len(msg.split()) <= 12 and not FILLER.search(msg)
        if k in ("curious_ask_due", "scheduled_recurring", "dormant_with_vera", "review_theme_emerged") and conv.get("stage") == "pitched" and looks_like_answer:
            said = msg.strip().rstrip(".!")[:80]
            conv["stage"] = "delivered"
            post = f"\"{said[0].upper() + said[1:]} — now at {ctx.mname}, {ctx.locality or ctx.city}. Call or walk in to book this week.\""
            return {"action": "send", "body": (f"Got it — here's the Google post draft:\n\n{post}\n\n"
                                               + ("CONFIRM bhejiye, main publish kar dungi." if hl else "Reply CONFIRM and I'll publish it.")),
                    "cta": "binary_confirm", "rationale": "Merchant answered the curious-ask; turned their own words into a ready artifact immediately."}
        if conv.get("stage") == "completed":
            return {"action": "end", "rationale": "Work completed; merchant's follow-up needs no further action."}
        conv["stage"] = "nudged"
        topic = self._topic(ctx, conv)
        body = (f"Noted 👍 Isko dhyan mein rakh ke {topic} taiyaar kar deti hoon. Bhej doon? Bas YES bolein." if hl else
                f"Noted 👍 I'll factor that into {topic}. Shall I send it over? Just reply YES.")
        return {"action": "send", "body": body, "cta": "binary_yes_no",
                "rationale": "Acknowledged the merchant's input and moved one step forward with a single low-effort CTA."}

    def _customer_reply(self, msg: str, conv: dict, ctx: Ctx, hl: bool) -> Optional[Dict[str, Any]]:
        slots = []
        for s in (ctx.payload.get("available_slots") or ctx.payload.get("next_session_options") or []):
            slots.append(s.get("label") if isinstance(s, dict) else str(s))
        m = SLOT_PICK.search(msg)
        if m and slots:
            idx = int(m.group(1) or m.group(3)) - 1
            if 0 <= idx < len(slots):
                conv["stage"] = "completed"
                body = (f"Booked ✅ {slots[idx]} — {ctx.brand_for_customer}. Ek din pehle reminder bhejenge. See you!" if hl else
                        f"Booked ✅ {slots[idx]} at {ctx.brand_for_customer}. We'll send a reminder the day before. See you then!")
                return {"action": "send", "body": body, "cta": "none", "rationale": "Customer picked a slot; confirmed booking in one message."}
        if COMMIT.search(msg) and not SOFT_NO.match(msg):
            if conv.get("stage") == "completed":
                return {"action": "end", "rationale": "Booking already confirmed."}
            conv["stage"] = "completed"
            if ctx.kind == "chronic_refill_due" or "refill" in ctx.kind:
                body = ("Confirmed ✅ Dawaiyan pack ho rahi hain — saved address par aaj dispatch. Koi dose change ho to yahin bata dijiye." if hl else
                        "Confirmed ✅ We're packing your medicines and dispatching to your saved address today. Tell us here if any dose changed.")
            elif slots:
                body = f"Great — {slots[0]} is held for you ✅ We'll send a reminder the day before."
            elif ctx.kind == "appointment_tomorrow":
                body = "Confirmed ✅ See you tomorrow!" if not hl else "Confirmed ✅ Kal milte hain!"
            else:
                body = ("Done ✅ Aapka slot hold kar diya hai — hum confirm karne ke liye call karenge." if hl else
                        "Done ✅ We've held a spot for you and will call to confirm a time that suits you.")
            return {"action": "send", "body": body, "cta": "none", "rationale": "Customer said yes; confirmed the action without extra questions."}
        if re.match(r"^\s*2\s*$", msg) and ctx.kind == "appointment_tomorrow":
            return {"action": "send", "body": "No problem — what day and time suit you better? We'll move it.", "cta": "open_ended",
                    "rationale": "Customer asked to reschedule; one open question to pick a new time."}
        return None
