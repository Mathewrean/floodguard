"""Optional operator-only AI wording. Never controls risk, routing or alert delivery."""

import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")


def _gemini(prompt, key, model):
    if not MODEL_ID.fullmatch(model):
        raise ValueError("Invalid model ID")
    reply = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": key},
        json={"contents": [{"parts": [{"text": prompt}]}],
              "generationConfig": {"maxOutputTokens": 120}},
        timeout=(2, 4), allow_redirects=False,
    )
    if reply.status_code != 200:
        raise ValueError("Gemini unavailable")
    return reply.json()["candidates"][0]["content"]["parts"][0]["text"]


def _groq(prompt, key, model):
    if not MODEL_ID.fullmatch(model):
        raise ValueError("Invalid model ID")
    reply = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "messages": [{"role": "user", "content": prompt}],
              "max_tokens": 120},
        timeout=(2, 4), allow_redirects=False,
    )
    if reply.status_code != 200:
        raise ValueError("Groq unavailable")
    return reply.json()["choices"][0]["message"]["content"]


def advisory_summary(risk_counts):
    if not getattr(settings, "FLOODGUARD_AI_ADVISORY_ENABLED", False):
        return None, "local"
    summary = ", ".join(f"{label}: {int(count)}" for label, count in risk_counts.items())
    prompt = ("Rephrase these aggregate experimental flood-risk index counts in one brief sentence. "
              "Do not invent facts, give instructions, identify a safe area, or forecast future risk. "
              f"Counts: {summary}.")
    providers = (
        ("gemini", _gemini, getattr(settings, "GEMINI_API_KEY", ""),
         getattr(settings, "GEMINI_ADVISORY_MODEL", "")),
        ("groq", _groq, getattr(settings, "GROQ_API_KEY", ""),
         getattr(settings, "GROQ_ADVISORY_MODEL", "")),
    )
    for name, provider, key, model in providers:
        if not key or not model:
            continue
        try:
            result = " ".join(provider(prompt, key, model).split())
            if result and len(result) <= 500 and "<" not in result and ">" not in result:
                return result, name
        except (requests.RequestException, AttributeError, IndexError, KeyError, TypeError, ValueError):
            logger.warning("Optional %s advisory unavailable; using next summary option", name)
    return None, "local"
