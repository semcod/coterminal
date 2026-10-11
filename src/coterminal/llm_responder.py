"""SubLLM Gemini integration for intelligent response generation."""

from __future__ import annotations

import os
from typing import Optional


def generate_llm_reply(
    agent_name: str,
    cwd: Optional[str],
    user_hint: Optional[str] = None,
    timeout_seconds: float = 15.0,
) -> Optional[str]:
    """Generate a dynamic intelligent reply using SubLLM (Gemini via agy provider)."""
    try:
        import subllm

        # Prioritize agy (Google Gemini) provider
        os.environ["SUBLLM_PROVIDER_ORDER"] = "agy,openrouter,zai"

        prompt = (
            f"Jesteś automatycznym asystentem nadzorującym agenta deweloperskiego {agent_name} "
            f"pracującego w katalogu: {cwd or 'nieznany'}. "
            f"Agent CLI zatrzymał się i oczekuje na prompt/odpowiedź od programisty.\n"
        )
        if user_hint:
            prompt += f"Wskazówka od użytkownika: {user_hint}\n"
        prompt += (
            "Napisz krótką, zwięzłą (1-2 zdania) i konkretną instrukcję po polsku lub angielsku, "
            "nakazującą kontynuowanie realizacji zadań, weryfikację testów i raportowanie postępów. "
            "Odpowiedz wyłącznie treścią polecenia bez komentarzy wstępnych."
        )

        resp = subllm.complete(
            application="wellman",
            function="standard-selection",
            messages=[{"role": "user", "content": prompt}],
            timeout_seconds=timeout_seconds,
        )
        if resp and resp.content:
            return resp.content.strip()
    except Exception as e:
        print(f"[subllm] Warning: dynamic LLM response generation fallback: {e}")

    return None
