# Role: Unit tests for VadEndpoint using synthetic audio: silence, endpointing, blip rejection, max length, and pre-roll.
# Inputs: Synthetic 16 kHz mono int16 PCM frames and deterministic energy-based scorer (plus Silero ONNX smoke test).
# Output: Pytest assertions on VadEvent sequences and emitted audio buffers.
# Threats: Off-by-one chunk math, pre-roll missing or duplicated, blips leaking through, infinite utterance on continuous speech.
# Stack: numpy, pytest, confuse_in.vad
from __future__ import annotations

import numpy as np

from confuse_in.vad import CHUNK_SAMPLES, SAMPLE_RATE, VadEndpoint


def _pcm_chunk(amplitude: int, samples: int = CHUNK_SAMPLES) -> bytes:
    return np.full(samples, amplitude, dtype="<i2").tobytes()


def _energy_scorer(chunk: np.ndarray) -> float:
    return 0.9 if float(np.max(np.abs(chunk))) > 0.1 else 0.05


def _cfg(**overrides):
    vad = {
        "threshold": 0.5,
        "pre_roll_ms": 300,
        "min_speech_ms": 250,
        "silence_ms": 400,
        "max_utterance_ms": 15000,
    }
    vad.update(overrides)
    return {"vad": vad}


def test_silence_produces_no_events():
    vad = VadEndpoint(_cfg(), scorer=_energy_scorer)
    for _ in range(40):
        assert vad.feed(_pcm_chunk(0)) == []


def test_tone_bursts_separated_by_silence_endpoint_cleanly():
    vad = VadEndpoint(_cfg(silence_ms=320, min_speech_ms=128), scorer=_energy_scorer)
    events = []
    # Burst 1: 10 chunks speech (320 ms) + 12 chunks silence (384 ms >= 320 ms)
    for _ in range(10):
        events.extend(vad.feed(_pcm_chunk(12000)))
    for _ in range(12):
        events.extend(vad.feed(_pcm_chunk(0)))
    # Burst 2: 8 chunks speech (256 ms) + 12 chunks silence
    for _ in range(8):
        events.extend(vad.feed(_pcm_chunk(12000)))
    for _ in range(12):
        events.extend(vad.feed(_pcm_chunk(0)))

    ended = [e for e in events if e.kind == "speech_ended"]
    started = [e for e in events if e.kind == "speech_started"]
    assert len(started) == 2
    assert len(ended) == 2
    assert not ended[0].discarded and ended[0].speech_ms == 320
    assert not ended[1].discarded and ended[1].speech_ms == 256


def test_blip_below_minimum_length_is_discarded():
    vad = VadEndpoint(_cfg(min_speech_ms=250, silence_ms=160), scorer=_energy_scorer)
    events = []
    # 3 speech chunks = 96 ms < 250 ms
    for _ in range(3):
        events.extend(vad.feed(_pcm_chunk(12000)))
    for _ in range(6):
        events.extend(vad.feed(_pcm_chunk(0)))

    ended = [e for e in events if e.kind == "speech_ended"]
    assert len(ended) == 1
    assert ended[0].discarded is True
    assert ended[0].audio is None


def test_too_long_utterance_hits_hard_max_cap():
    vad = VadEndpoint(_cfg(pre_roll_ms=64, max_utterance_ms=640, min_speech_ms=128), scorer=_energy_scorer)
    events = []
    for _ in range(30):
        events.extend(vad.feed(_pcm_chunk(12000)))

    ended = [e for e in events if e.kind == "speech_ended"]
    assert len(ended) >= 1
    assert ended[0].discarded is False
    assert len(ended[0].audio) == int(640 / 32) * CHUNK_SAMPLES


def test_pre_roll_preserves_leading_audio():
    vad = VadEndpoint(_cfg(pre_roll_ms=300, min_speech_ms=128, silence_ms=160), scorer=_energy_scorer)
    # 10 chunks of low-level marker (below speech threshold 0.1) = 320 ms
    marker = _pcm_chunk(1000)  # ~0.0305 float32
    for _ in range(10):
        assert vad.feed(marker) == []

    events = []
    for _ in range(5):  # 160 ms speech
        events.extend(vad.feed(_pcm_chunk(15000)))
    for _ in range(6):  # 192 ms silence -> end
        events.extend(vad.feed(_pcm_chunk(0)))

    ended = [e for e in events if e.kind == "speech_ended"]
    assert len(ended) == 1
    audio = ended[0].audio
    assert audio is not None
    # First chunk of emitted audio must be the pre-roll marker (~0.0305), not silence or clipped speech
    assert 0.02 < float(np.mean(audio[:CHUNK_SAMPLES])) < 0.05


def test_silero_vad_onnx_runs_on_silence():
    vad = VadEndpoint(_cfg())
    silence = np.zeros(SAMPLE_RATE // 2, dtype="<i2").tobytes()
    events = vad.feed(silence)
    assert events == []
