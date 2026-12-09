"""Sarvam text-to-speech: request shape, speaker by persona gender, caching, errors and the /api/tts route.

Sarvam is mocked, so these tests use no credit and need no key.
"""
import base64

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.voice import tts

MP3 = b"\xff\xf3fake-mp3"


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else {"request_id": "r1", "audios": [base64.b64encode(MP3).decode()]}
        self.text = str(self._payload)

    def json(self):
        return self._payload


@pytest.fixture
def sarvam(monkeypatch):
    """Record the requests sent to Sarvam; tests set .response to change the reply."""
    calls = []

    class Fake:
        response = FakeResponse()

    def post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        if isinstance(Fake.response, Exception):
            raise Fake.response
        return Fake.response

    monkeypatch.setattr(config, "SARVAM_API_KEY", "sk_test")
    monkeypatch.setattr(tts.httpx, "post", post)
    tts._cache.clear()
    Fake.calls = calls
    yield Fake
    tts._cache.clear()


def test_request_shape_and_odia_code(sarvam):
    audio, info = tts.synthesize("ନମସ୍କାର, ମୁଁ ଅନନ୍ୟା", "Odia", "female")
    assert audio == MP3 and info["language_code"] == "od-IN" and not info["cached"]
    req = sarvam.calls[0]
    assert req["url"] == tts.TTS_URL
    assert req["headers"] == {"api-subscription-key": "sk_test"}
    assert req["json"]["language_code"] == "od-IN"            # Sarvam's code, not the browser's "or-IN"
    assert req["json"]["model"] == config.SARVAM_TTS_MODEL
    assert req["json"]["output_audio_codec"] == "mp3"


def test_speaker_follows_persona_gender(sarvam):
    tts.synthesize("নমস্কার", "Bengali", "male")
    tts.synthesize("নমস্কার", "Bengali", "female")
    assert [c["json"]["speaker"] for c in sarvam.calls] == [config.SARVAM_SPEAKER_MALE, config.SARVAM_SPEAKER_FEMALE]


def test_repeated_line_is_served_from_cache(sarvam):
    tts.synthesize("एक सेकंड", "Hindi", "female")
    audio, info = tts.synthesize("एक  सेकंड ", "Hindi", "female")      # same line, extra spaces
    assert audio == MP3 and info["cached"] and len(sarvam.calls) == 1


def test_assamese_is_not_offered():
    assert "Assamese" not in tts.LANGUAGE_CODES
    with pytest.raises(tts.TTSError) as exc:
        tts.synthesize("নমস্কাৰ", "Assamese")
    assert exc.value.status in (422, 503)


def test_long_text_is_cut_to_the_limit(sarvam):
    tts.synthesize("क" * (tts.MAX_CHARS + 100), "Hindi")
    assert len(sarvam.calls[0]["json"]["text"]) == tts.MAX_CHARS


def test_no_key_means_unavailable(monkeypatch):
    monkeypatch.setattr(config, "SARVAM_API_KEY", "")
    assert not tts.available()
    with pytest.raises(tts.TTSError) as exc:
        tts.synthesize("hello", "English")
    assert exc.value.status == 503


@pytest.mark.parametrize("response, status", [
    (FakeResponse(429, {"error": {"message": "quota exceeded"}}), 429),
    (FakeResponse(500, {"error": {"message": "boom"}}), 502),
    (FakeResponse(200, {"audios": []}), 502),
    (httpx.ConnectTimeout("slow"), 502),
])
def test_errors_become_tts_errors(sarvam, response, status):
    sarvam.response = response
    with pytest.raises(tts.TTSError) as exc:
        tts.synthesize("hello", "English")
    assert exc.value.status == status


def test_api_route_returns_mp3(sarvam):
    from app.server import app
    client = TestClient(app)
    r = client.post("/api/tts", json={"text": "ନମସ୍କାର", "language": "Odia", "gender": "male"})
    assert r.status_code == 200 and r.content == MP3
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.headers["x-tts-speaker"] == config.SARVAM_SPEAKER_MALE


def test_api_route_errors_let_the_console_fall_back(sarvam):
    from app.server import app
    client = TestClient(app)
    sarvam.response = FakeResponse(429, {"error": {"message": "quota exceeded"}})
    assert client.post("/api/tts", json={"text": "hi", "language": "English"}).status_code == 429
    assert client.post("/api/tts", json={"text": "hi", "language": "Assamese"}).status_code == 422
    assert client.post("/api/tts", json={"text": "hi", "language": "Hindi", "gender": "robot"}).status_code == 422


def test_config_tells_the_console_which_languages_sarvam_speaks(sarvam):
    from app.server import app
    cfg = TestClient(app).get("/api/config").json()
    assert cfg["sarvam_tts"] is True
    assert "Odia" in cfg["sarvam_languages"] and "Assamese" not in cfg["sarvam_languages"]
