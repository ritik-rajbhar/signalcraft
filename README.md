# Vera: grounded merchant engagement engine (magicpin AI Challenge)

A stateful bot that implements all five judge endpoints, plus a built-in **Studio UI** at `/` where reviewers can inspect every decision.

## Approach

**One signal per message, every fact traceable.** The judge rewards specificity, category and merchant fit, and a single reason to reply now. It penalises invented data hardest. So the core is a **deterministic, evidence-grounded composer**, not a free-form LLM prompt:

1. **Context views** (`vera/context.py`). Derives facts from the 4 contexts and never invents them. Examples: CTR vs peer, worst/best 7-day delta, matching a digest `patient_segment` to a `customer_aggregate` count, live offers vs catalogue offers, positive/negative review themes, and the current seasonal beat.
2. **Trigger router** (`vera/composer.py`). 25+ handlers cover every kind in the dataset. Fuzzy routing, digest-reference routing and metric/delta routing pick a handler for new kinds. A grounded generic path handles anything else using only payload facts.
3. **Judgment, not templating.** Some examples:
   - A Saturday IPL match: the digest says covers drop about 12%, so the bot says skip the dine-in promo and push delivery.
   - Diwali 188 days out: plan now, promote later.
   - A competitor undercutting by ₹100: don't race on price; use the merchant's own review strength.
   - A "dip" trigger whose data shows no dip: say so honestly and point to the real CTR gap.
4. **Voice and language.** Each category has its own register (clinical peer, fellow operator, coach, neighbourhood pharmacist). Hindi-English code-mix is chosen from the merchant's city and languages, and from the customer's `language_pref`. Customer messages are signed by the merchant (`send_as = merchant_on_behalf`) and only sent with consent. Without consent, the bot briefs the merchant instead.
5. **Single CTA, last sentence.** YES / CONFIRM / slot 1-2.
6. **Validator** (`vera/validate.py`). Every number in the body is traced back to the contexts. It also blocks taboo vocabulary, URLs and multiple CTAs.
7. **Optional LLM polish** (`vera/llm.py`). Temperature 0, provider-agnostic. A rewrite is accepted only if it adds zero new numbers or facts. Otherwise the deterministic draft ships.

**Reply engine** (`vera/conversation.py`):
- **Auto-replies** are detected by pattern and by exact repeats, counted per merchant across conversations: nudge, then wait 24h, then end.
- **Commitments** ("yes", "let's do it", "kar do", "1") switch the bot into action mode. It delivers the artifact (draft post, customer note, checklist) and asks for CONFIRM. It never re-qualifies.
- **Hostile or opt-out messages** end the conversation and suppress further sends.
- **Off-topic asks** (GST, loans and similar) get a one-line decline and a redirect.
- **Questions** get grounded answers.
- **Language** is re-detected every turn.
- **No message body is ever repeated** within a conversation.

**Tick planner** (`vera/server.py`):
- Ranks triggers by urgency and caps sends at 2 merchant-facing per merchant per tick.
- Never resends a trigger or suppression key.
- Composes in parallel within a 20s budget, falling back to deterministic output if time runs out.
- Returns `[]` when there's nothing worth sending.

## Tradeoffs

- **Deterministic first.** Output is reproducible, takes under 5 ms per message, and can't hallucinate. The cost is less stylistic variety than a pure LLM. The LLM layer can add fluency, but it's gated by the validator.
- **Generated (placeholder) triggers** carry no payload. The bot falls back to the merchant's own numbers and the category's seasonal and trend data, rather than generic copy.
- **In-memory state**, with an optional JSON snapshot (`VERA_STATE_FILE`) so a host restart doesn't lose the 255 warmup contexts. `/v1/teardown` wipes both.

## What would help most

Real booking slots for every customer trigger, review counts and ratings on every merchant, and a richer `payload` for generated triggers.

## Run

```bash
pip install -r requirements.txt
python main.py                          # http://localhost:8080 (Studio UI at /)
python -m pytest -q                     # 111 tests: every trigger, API contract, replays
python scripts/local_judge.py           # full judge-flow harness (warmup → ticks → injection → replays)
python scripts/generate_submission.py   # submission.jsonl for the 30 canonical pairs
```

Optional env vars: `LLM_PROVIDER` (anthropic | openai | groq | openrouter | deepseek | gemini), `LLM_API_KEY`, `LLM_MODEL`, `TEAM_NAME`, `TEAM_MEMBERS`, `CONTACT_EMAIL`, `VERA_STATE_FILE`.

## Deploy

Render: `render.yaml` is included. Docker: `docker build -t vera . && docker run -p 8080:8080 vera`. Submit the base URL; the judge calls `/v1/*`.
