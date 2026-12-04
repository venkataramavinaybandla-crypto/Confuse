# Role: End-to-end VoiceInput pipeline, session gating, transcript hold, confidence gate, and real-Whisper smoke tests.
# Inputs: Mock AudioSource, mock WhisperModel, mock PromptIO, and optional real small.en WhisperModel.
# Output: Pytest assertions on session gating, event order, hold cancel/edit/release, low-confidence y/n/e, and Whisper smoke test.
# Threats: Voice transcribing without an active session, Whisper blocking or failing silently, hold/confirm paths dropping commands.
# Stack: queue, threading, time, types, numpy, pytest, confuse_in.{stt,vad,voice}, confuse_in.audio
from __future__ import annotations

import queue
import time
from types import SimpleNamespace

import numpy as np
import pytest

from confuse_in.audio.base import AudioSource
from confuse_in.stt import Transcriber
from confuse_in.vad import CHUNK_SAMPLES, VadEndpoint
from confuse_in.voice import SessionHandle, VoiceInput


class FakeAudioSource(AudioSource):
    def __init__(self, chunks: list[bytes]) -> None:
        self._q: queue.Queue[bytes] = queue.Queue()
        for c in chunks:
            self._q.put(c)
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True

    def stop(self) -> None:
        self._running = False

    def read(self, timeout: float | None = 0.1) -> bytes | None:
        try:
            return self._q.get(timeout=timeout or 0.05)
        except queue.Empty:
            return None


class FakeWhisperModel:
    def __init__(self, text: str = "open readme", avg_logprob: float = -0.2, no_speech_prob: float = 0.05) -> None:
        self.text = text
        self.avg_logprob = avg_logprob
        self.no_speech_prob = no_speech_prob
        self.calls = 0

    def transcribe(self, audio, **kwargs):
        self.calls += 1
        seg = SimpleNamespace(text=self.text, avg_logprob=self.avg_logprob, no_speech_prob=self.no_speech_prob)
        return [seg], SimpleNamespace(language="en")


class FakePromptIO:
    def __init__(self, hold_action: str = "release", confirm_choice: str = "n", edited: str = "edited cmd") -> None:
        self.hold_action = hold_action
        self.confirm_choice = confirm_choice
        self.edited = edited
        self.confirmed_texts: list[str] = []

    def hold_for_action(self, text: str, hold_seconds: float, stop_event) -> str:
        return self.hold_action

    def wait_confirm(self, text: str, stop_event) -> str:
        self.confirmed_texts.append(text)
        return self.confirm_choice

    def edit_text(self, text: str) -> str:
        return self.edited


def _speech_then_silence_chunks() -> list[bytes]:
    speech = np.full(CHUNK_SAMPLES, 12000, dtype="<i2").tobytes()
    silence = np.zeros(CHUNK_SAMPLES, dtype="<i2").tobytes()
    return [speech] * 10 + [silence] * 16


def _energy_scorer(chunk: np.ndarray) -> float:
    return 0.9 if float(np.max(np.abs(chunk))) > 0.1 else 0.05


def _base_cfg() -> dict:
    return {
        "vad": {"threshold": 0.5, "pre_roll_ms": 64, "min_speech_ms": 128, "silence_ms": 256, "max_utterance_ms": 5000},
        "stt": {"model": "small.en", "device": "cpu", "compute_type": "int8", "beam_size": 1, "condition_on_previous_text": False, "prewarm": False},
        "voice": {"hold_seconds": 0.05, "avg_logprob_threshold": -0.8, "no_speech_prob_threshold": 0.6},
    }


def test_voice_inactive_without_active_session():
    model = FakeWhisperModel()
    voice = VoiceInput(
        cfg=_base_cfg(),
        audio_source=FakeAudioSource(_speech_then_silence_chunks()),
        vad=VadEndpoint(_base_cfg(), scorer=_energy_scorer),
        transcriber=Transcriber(_base_cfg(), model=model),
    )
    with pytest.raises(ValueError):
        voice.start(None)
    with pytest.raises(ValueError):
        voice.start(SessionHandle(active=False))
    assert not voice.is_active
    assert model.calls == 0


def _run_pipeline(model: FakeWhisperModel, prompt_io: FakePromptIO):
    events: list[tuple[str, dict]] = []
    commands: list[str] = []
    done = []

    def on_event(name: str, payload: dict) -> None:
        events.append((name, payload))
        if name in ("released", "cancelled"):
            done.append(name)

    cfg = _base_cfg()
    voice = VoiceInput(
        cfg=cfg,
        audio_source=FakeAudioSource(_speech_then_silence_chunks()),
        vad=VadEndpoint(cfg, scorer=_energy_scorer),
        transcriber=Transcriber(cfg, model=model),
        on_command=commands.append,
        on_event=on_event,
        prompt_io=prompt_io,
    )
    voice.start(SessionHandle(active=True))
    deadline = time.monotonic() + 3.0
    while not done and time.monotonic() < deadline:
        time.sleep(0.02)
    voice.stop()
    return events, commands


def test_pipeline_normal_release_and_typing_share_path():
    events, commands = _run_pipeline(FakeWhisperModel(text="run tests"), FakePromptIO(hold_action="release"))
    names = [e[0] for e in events]
    assert names == ["speech_started", "speech_ended", "transcript", "released"]
    assert commands == ["run tests"]

    # Typed input uses the same on_command path
    voice = VoiceInput(cfg=_base_cfg(), transcriber=Transcriber(_base_cfg(), model=FakeWhisperModel()), on_command=commands.append)
    voice.submit_text("git status")
    assert commands == ["run tests", "git status"]


def test_pipeline_hold_cancel_and_edit():
    events_c, cmds_c = _run_pipeline(FakeWhisperModel(text="delete all"), FakePromptIO(hold_action="cancel"))
    assert [e[0] for e in events_c] == ["speech_started", "speech_ended", "transcript", "cancelled"]
    assert cmds_c == []

    events_e, cmds_e = _run_pipeline(FakeWhisperModel(text="old text"), FakePromptIO(hold_action="edit", edited="new text"))
    assert [e[0] for e in events_e] == ["speech_started", "speech_ended", "transcript", "released"]
    assert cmds_e == ["new text"]


def test_pipeline_low_confidence_yne():
    low = FakeWhisperModel(text="maybe foo", avg_logprob=-1.5, no_speech_prob=0.1)
    pio_n = FakePromptIO(confirm_choice="n")
    events_n, cmds_n = _run_pipeline(low, pio_n)
    assert "low_confidence" in [e[0] for e in events_n]
    assert pio_n.confirmed_texts == ["maybe foo"]
    assert cmds_n == []

    pio_y = FakePromptIO(confirm_choice="y")
    events_y, cmds_y = _run_pipeline(low, pio_y)
    assert "low_confidence" in [e[0] for e in events_y]
    assert cmds_y == ["maybe foo"]

    pio_e = FakePromptIO(confirm_choice="e", edited="exact foo")
    events_e, cmds_e = _run_pipeline(low, pio_e)
    assert "low_confidence" in [e[0] for e in events_e]
    assert cmds_e == ["exact foo"]


def test_real_whisper_smoke():
    cfg = _base_cfg()
    cfg["stt"]["prewarm"] = True
    t = Transcriber(cfg)
    try:
        t.prewarm()
    except Exception as exc:
        pytest.skip(f"Whisper model '{t.model_name}' unavailable in this environment: {exc}")
    # Run one 0.5 s audio clip and verify latency is reported
    clip = np.zeros(8000, dtype=np.float32)
    res = t.transcribe(clip)
    assert res.latency_ms > 0.0
