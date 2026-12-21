"""Optional operator-only AI wording. Never controls risk, routing or alert delivery."""

import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")


class GeminiHTTPError(ValueError):
    """A safe provider failure carrying only an HTTP status, not the response."""

    def __init__(self, status):
        self.status = status
        super().__init__("Gemini request failed")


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
        raise GeminiHTTPError(reply.status_code)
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


def _prompt(risk_counts):
    summary = ", ".join(f"{label}: {int(count)}" for label, count in risk_counts.items())
    return ("Rephrase these aggregate experimental flood-risk index counts in one brief sentence. "
            "Do not invent facts, give instructions, identify a safe area, or forecast future risk. "
            f"Counts: {summary}.")


def _valid_text(value):
    result = " ".join(value.split())
    return result if result and len(result) <= 500 and "<" not in result and ">" not in result else None


def gemini_pilot_check(key, model):
    """Return a non-sensitive diagnostic; never log the key, body or output."""
    if not key:
        return False, "No key entered"
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
        return False, "Invalid model ID"
    try:
        if _valid_text(_gemini(_prompt({"LOW": 1, "MODERATE": 0, "HIGH": 0, "CRITICAL": 0}), key, model)):
            return True, "Gemini live check passed"
    except GeminiHTTPError as exc:
        reasons = {
            400: "Request rejected; check the key and model configuration",
            401: "Authentication failed; check the key you entered",
            403: "Access denied; check the key restrictions and project access",
            404: "Model not available to this project; confirm the model ID in AI Studio",
            429: "Quota or rate limit reached; check this project's usage",
        }
        detail = reasons.get(exc.status, "Provider or network service unavailable" if exc.status >= 500 else "Provider rejected the request")
        return False, f"HTTP {exc.status}: {detail}"
    except requests.Timeout:
        return False, "Connection or response timed out"
    except requests.RequestException:
        return False, "Network connection to Gemini failed"
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False, "Provider did not return usable text"
    return False, "Provider did not return usable text"


def advisory_summary(risk_counts):
    if not getattr(settings, "FLOODGUARD_AI_ADVISORY_ENABLED", False):
        return None, "local"
    prompt = _prompt(risk_counts)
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
            result = _valid_text(provider(prompt, key, model))
            if result:
                return result, name
        except (requests.RequestException, AttributeError, IndexError, KeyError, TypeError, ValueError):
            logger.warning("Optional %s advisory unavailable; using next summary option", name)
    return None, "local"
