"""Optional LLM polish layer (provider-agnostic, temperature 0).

The deterministic composer already produces a complete, grounded message. When an
LLM key is configured, we ask the model to *rewrite for fluency only* — same facts,
same CTA, same language — and accept the rewrite only if it passes the grounding
validator. Any failure/timeout silently keeps the deterministic draft.

Env:
  LLM_PROVIDER = anthropic | openai | groq | openrouter | deepseek | gemini | none (default)
  LLM_API_KEY  = key (or ANTHROPIC_API_KEY / OPENAI_API_KEY / GROQ_API_KEY ...)
  LLM_MODEL    = optional model override
  LLM_TIMEOUT  = seconds per call (default 8)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from typing import Optional

import httpx

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-4o-mini",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "anthropic/claude-sonnet-5-5",
    "deepseek": "deepseek-chat",
    "gemini": "gemini-2.0-flash",
}
OPENAI_COMPAT = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
}

SYSTEM = """You polish WhatsApp messages written by Vera, magicpin's merchant-growth assistant.
Rewrite the DRAFT so it reads naturally, like a sharp human account manager — but:
- Keep EVERY fact, number, name, price, date and source exactly as in the draft. Add NO new numbers, names, claims, offers or sources.
- Keep the same language register (if the draft mixes Hindi-English, keep that mix).
- Keep exactly one call-to-action and keep it as the final sentence (same reply keyword, e.g. YES / CONFIRM / 1/2).
- No URLs, no hype words, no 'I hope you are doing well' preambles, no emojis unless the draft has them.
- Do not make it longer than the draft by more than 10%. Shorter is fine.
Return ONLY the rewritten message text."""


class LLM:
    def __init__(self):
        self.provider = (os.getenv("LLM_PROVIDER") or "none").lower().strip()
        key_env = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY",
                   "openrouter": "OPENROUTER_API_KEY", "deepseek": "DEEPSEEK_API_KEY", "gemini": "GEMINI_API_KEY"}
        self.key = os.getenv("LLM_API_KEY") or os.getenv(key_env.get(self.provider, ""), "")
        self.model = os.getenv("LLM_MODEL") or DEFAULT_MODELS.get(self.provider, "")
        self.timeout = float(os.getenv("LLM_TIMEOUT", "8"))
        self._cache: dict = {}
        self._lock = threading.Lock()
        self.calls = 0
        self.failures = 0

    @property
    def enabled(self) -> bool:
        return self.provider in DEFAULT_MODELS and bool(self.key)

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}" if self.enabled else "deterministic (no LLM)"

    def complete(self, system: str, user: str, max_tokens: int = 600) -> Optional[str]:
        if not self.enabled:
            return None
        ck = hashlib.sha1((self.model + system + user).encode()).hexdigest()
        with self._lock:
            if ck in self._cache:
                return self._cache[ck]
        self.calls += 1
        try:
            if self.provider == "anthropic":
                r = httpx.post("https://api.anthropic.com/v1/messages", timeout=self.timeout,
                               headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                               json={"model": self.model, "max_tokens": max_tokens, "temperature": 0, "system": system,
                                     "messages": [{"role": "user", "content": user}]})
                r.raise_for_status()
                text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
            elif self.provider == "gemini":
                r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                               params={"key": self.key}, timeout=self.timeout,
                               json={"systemInstruction": {"parts": [{"text": system}]},
                                     "contents": [{"parts": [{"text": user}]}],
                                     "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokens}})
                r.raise_for_status()
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            else:
                r = httpx.post(OPENAI_COMPAT[self.provider], timeout=self.timeout,
                               headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
                               json={"model": self.model, "temperature": 0, "max_tokens": max_tokens,
                                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
                r.raise_for_status()
                text = r.json()["choices"][0]["message"]["content"]
        except Exception:
            self.failures += 1
            return None
        text = (text or "").strip().strip('"').strip()
        text = re.sub(r"^(here('| i)s.*?:\s*)", "", text, flags=re.I)
        with self._lock:
            self._cache[ck] = text
        return text or None

    def polish(self, draft: str, facts: list, category: str, audience: str) -> Optional[str]:
        user = (f"Category: {category}\nAudience: {audience}\nFacts the draft relies on: {json.dumps(facts, ensure_ascii=False)}\n\n"
                f"DRAFT:\n{draft}")
        return self.complete(SYSTEM, user)


llm = LLM()
