"""Server-side speech-to-text: Groq Whisper (free tier) behind one function.

Why it exists next to the browser's Web Speech API: the browser recogniser is locked to one locale,
while Whisper detects the spoken language itself, which is what a mid-call language switch needs.
The adapter returns a confidence so the agent can ask the retailer to repeat (scenario CS18).
"""
from __future__ import annotations

import math
import time

from app import config
from app.language import LANGUAGES, WHISPER_CODES

STT_MODEL = "whisper-large-v3-turbo"
# Whisper reports a language name or code; map the ones we can meet in this market
_NAME_TO_LANGUAGE = {**{lang.lower(): lang for lang in LANGUAGES}, **{c: lang for lang, c in WHISPER_CODES.items()},
                     "urdu": "Hindi", "ur": "Hindi", "oriya": "Odia"}


class STTError(Exception):
    pass


def available() -> bool:
    return bool(config.GROQ_API_KEY)


def transcribe(audio: bytes, filename: str = "turn.webm", language_hint: str | None = None) -> dict:
    """Return {"text", "language", "confidence", "ms"}. language_hint=None lets Whisper detect it."""
    if not config.GROQ_API_KEY:
        raise STTError("GROQ_API_KEY is not set, so Whisper STT is unavailable. Use the browser recogniser.")
    if not audio:
        return {"text": "", "language": None, "confidence": None, "ms": 0}
    import groq
    client = groq.Groq(api_key=config.GROQ_API_KEY, max_retries=1, timeout=30)
    kwargs = {"file": (filename, audio), "model": STT_MODEL, "response_format": "verbose_json", "temperature": 0}
    if language_hint and language_hint in WHISPER_CODES:
        kwargs["language"] = WHISPER_CODES[language_hint]
    t0 = time.perf_counter()
    try:
        resp = client.audio.transcriptions.create(**kwargs)
    except groq.APIError as exc:
        raise STTError(f"Whisper failed: {str(exc)[:200]}") from exc
    ms = int((time.perf_counter() - t0) * 1000)

    data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
    segments = data.get("segments") or []
    confidence = None
    if segments:
        # mean per-token probability, discounted when Whisper thinks the clip is not speech
        probs = [math.exp(s.get("avg_logprob", 0.0)) * (1 - s.get("no_speech_prob", 0.0)) for s in segments]
        confidence = round(sum(probs) / len(probs), 2)
    lang_raw = str(data.get("language") or "").lower()
    return {"text": (data.get("text") or "").strip(), "language": _NAME_TO_LANGUAGE.get(lang_raw),
            "confidence": confidence, "ms": ms}
