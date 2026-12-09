"""Server-side text-to-speech: Sarvam AI "Bulbul" behind one function.

Browsers lack voices for several call languages: no browser has Odia, and Chrome on Linux has only Hindi and
English. Sarvam speaks 11 Indian languages with a male and a female voice, so the console uses it where the
browser has no voice (or always, if chosen in Settings). The key stays on this server; the browser only gets
the audio. Assamese is not offered by Sarvam, so Assamese calls stay text-only.
"""
from __future__ import annotations

import base64
import threading
import time
from collections import OrderedDict

import httpx

from app import config

TTS_URL = "https://api.sarvam.ai/text-to-speech"
MAX_CHARS = 2500                      # Sarvam's limit per request
# Sarvam language codes (Odia is "od-IN", not the browser's "or-IN")
LANGUAGE_CODES = {"Hindi": "hi-IN", "English": "en-IN", "Tamil": "ta-IN", "Telugu": "te-IN", "Kannada": "kn-IN",
                  "Malayalam": "ml-IN", "Marathi": "mr-IN", "Gujarati": "gu-IN", "Bengali": "bn-IN", "Odia": "od-IN"}
MIME = "audio/mpeg"

_cache: OrderedDict[tuple, bytes] = OrderedDict()   # fixed lines (greeting, filler) repeat across calls
_CACHE_SIZE = 64
_lock = threading.Lock()


class TTSError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def available() -> bool:
    return bool(config.SARVAM_API_KEY)


def speaker_for(gender: str) -> str:
    return config.SARVAM_SPEAKER_MALE if gender == "male" else config.SARVAM_SPEAKER_FEMALE


def synthesize(text: str, language: str, gender: str = "female") -> tuple[bytes, dict]:
    """Return (mp3 bytes, info). info = {"speaker", "language_code", "ms", "cached"}."""
    if not config.SARVAM_API_KEY:
        raise TTSError("SARVAM_API_KEY is not set, so the Sarvam voice is unavailable.", 503)
    code = LANGUAGE_CODES.get(language)
    if not code:
        raise TTSError(f"Sarvam has no {language} voice.", 422)
    text = " ".join((text or "").split())[:MAX_CHARS]
    if not text:
        raise TTSError("Nothing to speak.", 422)
    speaker = speaker_for(gender)
    key = (text, code, speaker, config.SARVAM_TTS_MODEL)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key], {"speaker": speaker, "language_code": code, "ms": 0, "cached": True}

    body = {"text": text, "language_code": code, "model": config.SARVAM_TTS_MODEL, "speaker": speaker,
            "pace": config.SARVAM_PACE, "output_audio_codec": "mp3", "speech_sample_rate": 22050}
    t0 = time.perf_counter()
    try:
        r = httpx.post(TTS_URL, json=body, headers={"api-subscription-key": config.SARVAM_API_KEY},
                       timeout=config.SARVAM_TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise TTSError(f"Sarvam request failed: {type(exc).__name__}") from exc
    ms = int((time.perf_counter() - t0) * 1000)
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            msg = r.text
        # 429 = rate limit or credit used up; the console falls back to the browser voice
        raise TTSError(f"Sarvam returned HTTP {r.status_code}: {str(msg)[:200]}", 429 if r.status_code == 429 else 502)
    try:
        audio = base64.b64decode(r.json()["audios"][0])
    except (ValueError, KeyError, IndexError) as exc:
        raise TTSError("Sarvam returned no audio.") from exc
    with _lock:
        _cache[key] = audio
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return audio, {"speaker": speaker, "language_code": code, "ms": ms, "cached": False}
