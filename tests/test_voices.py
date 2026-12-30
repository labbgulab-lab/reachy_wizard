import base64
import io
import json
import wave

import httpx
import pytest

from reachy_wizard.voices import (
    ElevenLabsVoice,
    GeminiVoice,
    VoiceError,
    available,
    load_keys,
)

KEY = "secret-test-key"


def make_wav(rate=24000, seconds=0.1):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x10\x00" * int(rate * seconds))
    return out.getvalue()


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def assert_good_wav(data):
    with wave.open(io.BytesIO(data)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
        assert w.getnframes() > 0


def gemini_reply(wav):
    return {"steps": [
        {"type": "thought", "content": []},
        {"type": "model_output", "content": [
            {"type": "audio", "data": base64.b64encode(wav).decode()}]},
    ]}


def test_gemini_sends_the_documented_request_and_returns_wav():
    seen = {}

    def handler(req):
        seen["url"], seen["key"] = str(req.url), req.headers["x-goog-api-key"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=gemini_reply(make_wav()))

    data = GeminiVoice(KEY, client(handler)).speak("שלום", "Kore")
    assert_good_wav(data)
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert seen["key"] == KEY
    assert seen["body"]["model"] == "gemini-3.8-flash-tts"
    assert seen["body"]["response_format"] == {"type": "audio"}
    assert seen["body"]["generation_config"]["speech_config"][0]["voice"] == "Kore"
    assert seen["body"]["input"][0]["content"][0]["text"] == "שלום"


def test_elevenlabs_sends_the_documented_request_and_returns_wav():
    seen = {}

    def handler(req):
        seen["url"], seen["key"] = str(req.url), req.headers["xi-api-key"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, content=make_wav())

    data = ElevenLabsVoice(KEY, client(handler)).speak("שלום", "v1")
    assert_good_wav(data)
    assert seen["url"] == "https://api.elevenlabs.io/v1/text-to-dialogue?output_format=wav_24000"
    assert seen["key"] == KEY
    assert seen["body"] == {"model_id": "eleven_v4",
                            "inputs": [{"text": "שלום", "voice_id": "v1"}]}


def test_elevenlabs_lists_every_page_of_voices():
    def handler(req):
        assert req.url.path == "/v2/voices"
        if "next_page_token" not in req.url.params:
            return httpx.Response(200, json={
                "voices": [{"voice_id": "a", "name": "Ann"}],
                "has_more": True, "next_page_token": "p2"})
        assert req.url.params["next_page_token"] == "p2"
        return httpx.Response(200, json={
            "voices": [{"voice_id": "b", "name": "Ben"}], "has_more": False})

    assert ElevenLabsVoice(KEY, client(handler)).voices() == [
        {"id": "a", "name": "Ann"}, {"id": "b", "name": "Ben"}]


def test_gemini_offers_kore_first():
    assert GeminiVoice(KEY, client(lambda r: None)).voices()[0] == {"id": "Kore", "name": "Kore"}


@pytest.mark.parametrize("make", [GeminiVoice, ElevenLabsVoice])
@pytest.mark.parametrize("status,code", [(401, "BAD_KEY"), (403, "BAD_KEY"),
                                         (429, "QUOTA"), (500, "FAILED")])
def test_service_errors_become_plain_messages_without_the_key(make, status, code):
    def handler(req):
        return httpx.Response(status, text=f"bad key {KEY}")

    with pytest.raises(VoiceError) as e:
        make(KEY, client(handler)).speak("שלום", "v")
    assert e.value.code == code
    assert KEY not in str(e.value)


def test_gemini_reports_a_wrong_key_sent_back_as_status_400():
    def handler(req):
        return httpx.Response(400, json={"error": {
            "message": "API key not valid.", "details": [{"reason": "API_KEY_INVALID"}]}})

    with pytest.raises(VoiceError) as e:
        GeminiVoice(KEY, client(handler)).speak("שלום", "v")
    assert e.value.code == "BAD_KEY"


@pytest.mark.parametrize("make", [GeminiVoice, ElevenLabsVoice])
def test_no_connection_is_reported_as_offline(make):
    def handler(req):
        raise httpx.ConnectError("no route")

    with pytest.raises(VoiceError) as e:
        make(KEY, client(handler)).speak("שלום", "v")
    assert e.value.code == "OFFLINE"


@pytest.mark.parametrize("make,reply", [
    (GeminiVoice, httpx.Response(200, json={"steps": []})),
    (GeminiVoice, httpx.Response(200, text="not json")),
    (ElevenLabsVoice, httpx.Response(200, content=b"not a wav")),
])
def test_a_reply_without_usable_audio_is_a_failure(make, reply):
    with pytest.raises(VoiceError) as e:
        make(KEY, client(lambda r: reply)).speak("שלום", "v")
    assert e.value.code == "FAILED"


def test_audio_at_another_rate_is_converted():
    v = ElevenLabsVoice(KEY, client(lambda r: httpx.Response(200, content=make_wav(48000))))
    data = v.speak("שלום", "v")
    assert_good_wav(data)
    with wave.open(io.BytesIO(data)) as w:
        assert abs(w.getnframes() / 24000 - 0.1) < 0.01


def test_a_streamed_wav_header_with_a_wrong_length_is_repaired():
    raw = bytearray(make_wav())
    raw[4:8] = b"\xff\xff\xff\xff"
    raw[40:44] = b"\xff\xff\xff\xff"
    v = ElevenLabsVoice(KEY, client(lambda r: httpx.Response(200, content=bytes(raw))))
    with wave.open(io.BytesIO(v.speak("שלום", "v"))) as w:
        assert w.getnframes() == 2400


def test_keys_come_from_the_environment_first_then_the_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "from-env")
    (tmp_path / "keys.json").write_text(
        '{"GEMINI_API_KEY": " g ", "ELEVENLABS_API_KEY": "from-file"}', encoding="utf-8-sig")
    assert load_keys(tmp_path) == {"gemini": "g", "elevenlabs": "from-env"}


def test_only_services_with_a_key_are_available(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert load_keys(tmp_path) == {}
    # ElevenLabs' quicker voices come with the same key.
    assert list(available({"elevenlabs": "x"})) == ["elevenlabs", "elevenlabs_quick"]
    assert list(available({"gemini": "x"})) == ["gemini"]


def test_the_quicker_elevenlabs_voice_asks_for_raw_sound_and_returns_wav():
    from reachy_wizard.voices import ElevenLabsQuickVoice

    seen = {}

    def handler(req):
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        return httpx.Response(200, content=b"\x01\x00\x02\x00" * 6000 + b"\x07")

    data = ElevenLabsQuickVoice(KEY, client(handler)).speak("שלום", "v1")
    assert_good_wav(data)
    assert seen["url"] == ("https://api.elevenlabs.io/v1/text-to-speech/v1/stream"
                           "?output_format=pcm_24000")
    assert seen["body"] == {"model_id": "eleven_v4_turbo", "text": "שלום"}
    with pytest.raises(VoiceError):
        ElevenLabsQuickVoice(KEY, client(lambda req: httpx.Response(200, content=b""))).speak("x", "v1")


@pytest.mark.parametrize("content", ['{"GEMINI_API_KEY": "abc",}', '["abc"]', "abc", ""])
def test_an_unreadable_keys_file_is_explained(tmp_path, monkeypatch, content):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    (tmp_path / "keys.json").write_text(content)
    with pytest.raises(VoiceError, match="keys.json") as e:
        load_keys(tmp_path)
    assert e.value.code == "BAD_FILE" and "abc" not in str(e.value)
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    assert load_keys(tmp_path) == {"gemini": "from-env"}


def test_notepads_extra_txt_ending_is_explained(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    (tmp_path / "keys.json.txt").write_text("{}")
    with pytest.raises(VoiceError, match="keys.json.txt"):
        load_keys(tmp_path)


def test_a_key_with_stray_letters_is_a_wrong_key():
    for make in (GeminiVoice, ElevenLabsVoice):
        with pytest.raises(VoiceError) as e:
            make("abc\u201d\u05d0").speak("שלום", "Kore")
        assert e.value.code == "BAD_KEY" and "abc" not in str(e.value)
