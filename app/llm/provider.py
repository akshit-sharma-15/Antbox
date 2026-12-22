import os
import re
import json
import time
import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


def clean_json_string(text: str) -> str:
    """Strips markdown code blocks and trims whitespace."""
    if not text:
        return ""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return text


@dataclass
class LLMCallResult:
    content: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    used_mock: bool = False


class LLMProvider:
    """Single swappable interface for Gemini, Groq, OpenRouter, OpenAI, and deterministic mock fallback."""

    def __init__(self):
        self.provider = os.getenv("LLM_PROVIDER", "gemini").lower()
        self.gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        self.openai_key = os.getenv("OPENAI_API_KEY")
        self.groq_key = os.getenv("GROQ_API_KEY")
        self.openrouter_key = os.getenv("OPENROUTER_API_KEY")

    def _has_real_key(self) -> bool:
        def valid(k: Optional[str]) -> bool:
            return bool(k and not k.startswith("your_") and "here" not in k.lower())

        return any([valid(self.gemini_key), valid(self.groq_key), valid(self.openrouter_key), valid(self.openai_key)])

    def _call_gemini(self, system_prompt: str, user_prompt: str, json_mode: bool) -> Optional[LLMCallResult]:
        if not self.gemini_key or self.gemini_key.startswith("your_"):
            return None
        t0 = time.perf_counter()
        try:
            from google import genai

            client = genai.Client(api_key=self.gemini_key)
            model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash-lite")
            config = {"temperature": 0.0, "seed": 42}
            if json_mode:
                config["response_mime_type"] = "application/json"
            full_prompt = f"{system_prompt}\n\n{user_prompt}" if system_prompt else user_prompt
            resp = client.models.generate_content(model=model, contents=full_prompt, config=config)
            dt = (time.perf_counter() - t0) * 1000.0
            usage = getattr(resp, "usage_metadata", None)
            tok_in = int(getattr(usage, "prompt_token_count", 0) or 0)
            tok_out = int(getattr(usage, "candidates_token_count", 0) or 0)
            # Gemini free tier cost = $0.00 (track nominal estimate if needed)
            return LLMCallResult(
                content=clean_json_string(resp.text or ""),
                model=model,
                tokens_in=tok_in,
                tokens_out=tok_out,
                latency_ms=round(dt, 2),
                cost_usd=0.0,
                used_mock=False,
            )
        except Exception as e:
            logger.warning(f"Gemini API call failed: {e}")
            return None

    def _call_openai_compat(
        self,
        api_key: Optional[str],
        base_url: Optional[str],
        model: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool,
    ) -> Optional[LLMCallResult]:
        if not api_key or api_key.startswith("your_"):
            return None
        t0 = time.perf_counter()
        try:
            import openai

            client = openai.OpenAI(api_key=api_key, base_url=base_url) if base_url else openai.OpenAI(api_key=api_key)
            kwargs = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.0,
                "seed": 42,
                "timeout": 20,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            resp = client.chat.completions.create(**kwargs)
            dt = (time.perf_counter() - t0) * 1000.0
            usage = getattr(resp, "usage", None)
            tok_in = int(getattr(usage, "prompt_tokens", 0) or 0)
            tok_out = int(getattr(usage, "completion_tokens", 0) or 0)
            return LLMCallResult(
                content=clean_json_string(resp.choices[0].message.content or ""),
                model=model,
                tokens_in=tok_in,
                tokens_out=tok_out,
                latency_ms=round(dt, 2),
                cost_usd=0.0,
                used_mock=False,
            )
        except Exception as e:
            logger.warning(f"OpenAI-compatible call ({model}) failed: {e}")
            return None

    def generate(self, system_prompt: str, user_prompt: str, json_mode: bool = True) -> LLMCallResult:
        if self.provider == "mock" or not self._has_real_key():
            return LLMCallResult(
                content=json.dumps({"mock": True}),
                model="mock-deterministic",
                tokens_in=0,
                tokens_out=0,
                latency_ms=0.1,
                cost_usd=0.0,
                used_mock=True,
            )

        res: Optional[LLMCallResult] = None
        if self.provider in ("gemini", "google"):
            res = self._call_gemini(system_prompt, user_prompt, json_mode)
        elif self.provider == "groq":
            res = self._call_openai_compat(
                self.groq_key,
                "https://api.groq.com/openai/v1",
                os.getenv("GROQ_MODEL", "llama-3.1-8b-instant"),
                system_prompt,
                user_prompt,
                json_mode,
            )
        elif self.provider == "openrouter":
            res = self._call_openai_compat(
                self.openrouter_key,
                "https://openrouter.ai/api/v1",
                os.getenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct"),
                system_prompt,
                user_prompt,
                json_mode,
            )
        elif self.provider == "openai":
            res = self._call_openai_compat(
                self.openai_key,
                None,
                os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                system_prompt,
                user_prompt,
                json_mode,
            )

        if res and res.content:
            return res

        return LLMCallResult(
            content=json.dumps({"mock": True}),
            model="mock-fallback",
            tokens_in=0,
            tokens_out=0,
            latency_ms=0.1,
            cost_usd=0.0,
            used_mock=True,
        )


llm_provider = LLMProvider()
