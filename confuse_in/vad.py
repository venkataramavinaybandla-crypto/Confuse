# Role: Silero VAD endpointing state machine with pre-roll, minimum blip rejection, silence timeout, and hard max utterance cap.
# Inputs: 16 kHz mono int16 PCM byte frames and vad config thresholds (threshold, pre_roll_ms, min_speech_ms, silence_ms, max_utterance_ms).
# Output: VadEvent objects (speech_started, speech_ended with float32 utterance audio or discarded=True).
# Threats: Clipping the first syllable without pre-roll, noise blips triggering Whisper, unbounded utterance buffering on continuous noise.
# Stack: collections, dataclasses, math, typing, numpy, torch, silero_vad
from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 512  # 32 ms at 16 kHz (required by Silero VAD)
CHUNK_MS = 32


@dataclass
class VadEvent:
    kind: str  # "speech_started" | "speech_ended"
    audio: np.ndarray | None = None
    speech_ms: int = 0
    discarded: bool = False


class _SileroScorer:
    """Lazy-loaded Silero VAD ONNX scorer."""

    def __init__(self) -> None:
        self._model: Any = None

    def _ensure(self) -> Any:
        if self._model is None:
            from silero_vad import load_silero_vad

            self._model = load_silero_vad(onnx=True)
        return self._model

    def __call__(self, chunk: np.ndarray) -> float:
        import torch

        model = self._ensure()
        tensor = torch.from_numpy(chunk)
        return float(model(tensor, SAMPLE_RATE).item())

    def reset(self) -> None:
        if self._model is not None and hasattr(self._model, "reset_states"):
            self._model.reset_states()


class VadEndpoint:
    """Buffers PCM16 frames into 512-sample chunks, runs Silero VAD, and segments utterances."""

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        scorer: Callable[[np.ndarray], float] | None = None,
    ) -> None:
        vad_cfg = (cfg or {}).get("vad", {})
        self.threshold = float(vad_cfg.get("threshold", 0.5))
        self.pre_roll_ms = int(vad_cfg.get("pre_roll_ms", 300))
        self.min_speech_ms = int(vad_cfg.get("min_speech_ms", 250))
        self.silence_ms = int(vad_cfg.get("silence_ms", 400))
        self.max_utterance_ms = int(vad_cfg.get("max_utterance_ms", 15000))

        self._scorer = scorer if scorer is not None else _SileroScorer()
        pre_roll_chunks = max(1, math.ceil(self.pre_roll_ms / CHUNK_MS))
        self._pre_roll: deque[np.ndarray] = deque(maxlen=pre_roll_chunks)
        self._pending = np.empty(0, dtype=np.float32)

        self._speaking = False
        self._speech_chunks: list[np.ndarray] = []
        self._active_speech_ms = 0
        self._trailing_silence_ms = 0

    def reset(self) -> None:
        self._speaking = False
        self._speech_chunks.clear()
        self._pre_roll.clear()
        self._pending = np.empty(0, dtype=np.float32)
        self._active_speech_ms = 0
        self._trailing_silence_ms = 0
        if hasattr(self._scorer, "reset"):
            self._scorer.reset()

    def feed(self, pcm: bytes) -> list[VadEvent]:
        """Feed 16 kHz mono int16 PCM bytes and return any VadEvents triggered."""
        if not pcm:
            return []
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if self._pending.size:
            self._pending = np.concatenate([self._pending, samples])
        else:
            self._pending = samples

        events: list[VadEvent] = []
        offset = 0
        total = self._pending.size
        while offset + CHUNK_SAMPLES <= total:
            chunk = self._pending[offset : offset + CHUNK_SAMPLES]
            offset += CHUNK_SAMPLES
            ev = self._process_chunk(chunk)
            if ev is not None:
                events.append(ev)
        self._pending = self._pending[offset:].copy() if offset < total else np.empty(0, dtype=np.float32)
        return events

    def flush(self) -> VadEvent | None:
        """Finalize any in-progress utterance (e.g. on stop)."""
        if not self._speaking:
            return None
        return self._finish_utterance()

    def _process_chunk(self, chunk: np.ndarray) -> VadEvent | None:
        prob = float(self._scorer(chunk))
        is_speech = prob >= self.threshold

        if not self._speaking:
            self._pre_roll.append(chunk)
            if is_speech:
                self._speaking = True
                self._speech_chunks = list(self._pre_roll)
                self._active_speech_ms = CHUNK_MS
                self._trailing_silence_ms = 0
                return VadEvent(kind="speech_started")
            return None

        self._speech_chunks.append(chunk)
        if is_speech:
            self._active_speech_ms += CHUNK_MS
            self._trailing_silence_ms = 0
        else:
            self._trailing_silence_ms += CHUNK_MS

        total_ms = len(self._speech_chunks) * CHUNK_MS
        if total_ms >= self.max_utterance_ms or self._trailing_silence_ms >= self.silence_ms:
            return self._finish_utterance()
        return None

    def _finish_utterance(self) -> VadEvent:
        chunks = self._speech_chunks
        speech_ms = self._active_speech_ms
        self._speaking = False
        self._speech_chunks = []
        self._pre_roll.clear()
        self._active_speech_ms = 0
        self._trailing_silence_ms = 0
        if hasattr(self._scorer, "reset"):
            self._scorer.reset()

        if speech_ms < self.min_speech_ms:
            return VadEvent(kind="speech_ended", audio=None, speech_ms=speech_ms, discarded=True)
        audio = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.float32)
        return VadEvent(kind="speech_ended", audio=audio, speech_ms=speech_ms, discarded=False)
