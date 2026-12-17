from ermis import ElevenLabsTts, HttpTts
from ermis.options import session_body


def test_elevenlabs_body_and_key_out_of_repr():
    tts = ElevenLabsTts(api_key="sk_x", voice_id="JBFqnCBsd6RMkjVDRZzb", voice_settings={"stability": 0.5})
    assert "sk_x" not in repr(tts)
    assert session_body(tts=tts)["tts"] == {
        "provider": "elevenlabs",
        "api_key": "sk_x",
        "voice_id": "JBFqnCBsd6RMkjVDRZzb",
        "voice_settings": {"stability": 0.5},
    }


def test_http_tts_body():
    body = session_body(
        tts=HttpTts(url="https://tts.exemplo.com/v1", headers={"authorization": "Bearer y"}, sample_rate=16000)
    )
    assert body["tts"] == {
        "provider": "http",
        "url": "https://tts.exemplo.com/v1",
        "headers": {"authorization": "Bearer y"},
        "sample_rate": 16000,
    }
    assert "tts" not in session_body()
