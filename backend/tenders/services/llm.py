"""Thin wrapper around Strands Agents.

If LLM_PROVIDER=none (or a call fails) every function returns None and the callers
fall back to rule-based logic, so the whole app keeps working without an API key.
"""
import json
import logging
import os
import re
import time

from django.conf import settings

log = logging.getLogger(__name__)


def enabled():
    return settings.LLM_PROVIDER in {"anthropic", "openai", "bedrock"}


def _model():
    provider = settings.LLM_PROVIDER
    if provider == "anthropic":
        from strands.models.anthropic import AnthropicModel

        return AnthropicModel(
            client_args={"api_key": settings.ANTHROPIC_API_KEY},
            model_id=settings.ANTHROPIC_MODEL,
            max_tokens=4096,
        )
    if provider == "openai":
        from strands.models.openai import OpenAIModel

        client_args = {"api_key": settings.OPENAI_API_KEY}
        # Any OpenAI-compatible service works (Gemini free tier, Groq, OpenRouter...)
        base_url = os.getenv("OPENAI_BASE_URL", "").strip()
        if base_url:
            client_args["base_url"] = base_url
        return OpenAIModel(
            client_args=client_args,
            model_id=settings.OPENAI_MODEL,
            params={"max_tokens": 4096, "temperature": 0.2},
        )
    from strands.models import BedrockModel

    return BedrockModel(model_id=settings.BEDROCK_MODEL, region_name=settings.AWS_REGION, temperature=0.2)


def ask(system, prompt):
    """Return the model's text answer, or None if the LLM is off / failed."""
    if not enabled():
        return None
    from strands import Agent

    # Free tiers have rate limits (HTTP 429), so retry a few times with a pause.
    for attempt, pause in enumerate((0, 6, 20), start=1):
        if pause:
            time.sleep(pause)
        try:
            agent = Agent(model=_model(), system_prompt=system, callback_handler=None)
            return str(agent(prompt)).strip()
        except Exception as exc:  # noqa: BLE001
            log.warning("LLM call failed (attempt %s/3): %s", attempt, exc)
    return None


def ask_json(system, prompt):
    text = ask(system + "\nReply with valid JSON only. No markdown fences, no commentary.", prompt)
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text).strip()
    starts = [(text.find(c), c, e) for c, e in (("[", "]"), ("{", "}")) if text.find(c) != -1]
    if not starts:
        return None
    start, _, closer = min(starts)
    end = text.rfind(closer)
    if end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
