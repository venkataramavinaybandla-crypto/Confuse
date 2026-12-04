# Role: faster-whisper transcription wrapper with auto CUDA/CPU selection, background pre-warm, and per-utterance latency reporting.
# Inputs: 16 kHz float32 audio arrays from VadEndpoint and stt settings from config.
# Output: TranscriptResult(text, avg_logprob, no_speech_prob, latency_ms); optional one-line download/ready progress callback.
# Threats: Cold-start lag on first command, Whisper VAD running twice, CUDA/compute_type mismatch, concurrent load/transcribe race.
# Stack: os, threading, time, dataclasses, typing, numpy, ctranslate2, faster_whisper
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass
class TranscriptResult:
    text: str
    avg_logprob: float
    no_speech_prob: float
    latency_ms: float


def resolve_device_and_compute(device: str, compute_type: str) -> tuple[str, str]:
    resolved_device = device
    if resolved_device == "auto":
        try:
            import ctranslate2

            resolved_device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            resolved_device = "cpu"
    resolved_compute = compute_type
    if resolved_compute == "auto":
        resolved_compute = "float16" if resolved_device == "cuda" else "int8"
    return resolved_device, resolved_compute


class Transcriber:
    """Runs faster-whisper with low-latency settings and background pre-warming."""

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        model: Any = None,
    ) -> None:
        stt_cfg = (cfg or {}).get("stt", {})
        self.model_name = str(stt_cfg.get("model", "small.en"))
        self.device, self.compute_type = resolve_device_and_compute(
            str(stt_cfg.get("device", "auto")),
            str(stt_cfg.get("compute_type", "auto")),
        )
        self.beam_size = int(stt_cfg.get("beam_size", 1))
        self.condition_on_previous_text = bool(stt_cfg.get("condition_on_previous_text", False))
        self.prewarm_enabled = bool(stt_cfg.get("prewarm", True))
        self.language = "en" if self.model_name.endswith(".en") else None

        self._model = model
        self._lock = threading.Lock()
        self._warmed = model is not None

    def _is_cached(self) -> bool:
        try:
            from faster_whisper.utils import download_model

            download_model(self.model_name, local_files_only=True)
            return True
        except Exception:
            return False

    def _ensure_model(self, on_status: Callable[[str], None] | None = None) -> Any:
        if self._model is not None:
            return self._model
        if on_status is not None and not self._is_cached():
            on_status(f"Downloading Whisper model '{self.model_name}' (first run only)...")
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            self.model_name,
            device=self.device,
            compute_type=self.compute_type,
        )
        return self._model

    def prewarm(self, on_status: Callable[[str], None] | None = None) -> None:
        with self._lock:
            t0 = time.perf_counter()
            model = self._ensure_model(on_status=on_status)
            if not self._warmed:
                dummy = np.zeros(8000, dtype=np.float32)
                segments, _info = model.transcribe(
                    dummy,
                    beam_size=self.beam_size,
                    condition_on_previous_text=self.condition_on_previous_text,
                    language=self.language,
                    word_timestamps=False,
                    vad_filter=False,
                )
                list(segments)
                self._warmed = True
                if on_status is not None:
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    on_status(f"Whisper ready ({self.model_name}, {self.device}/{self.compute_type}, {elapsed:.0f} ms).")

    def prewarm_async(self, on_status: Callable[[str], None] | None = None) -> threading.Thread | None:
        if not self.prewarm_enabled:
            return None
        thread = threading.Thread(target=self.prewarm, args=(on_status,), daemon=True, name="whisper-prewarm")
        thread.start()
        return thread

    def transcribe(self, audio: np.ndarray, on_status: Callable[[str], None] | None = None) -> TranscriptResult:
        t0 = time.perf_counter()
        with self._lock:
            model = self._ensure_model(on_status=on_status)
            segments_iter, _info = model.transcribe(
                audio,
                beam_size=self.beam_size,
                condition_on_previous_text=self.condition_on_previous_text,
                language=self.language,
                word_timestamps=False,
                vad_filter=False,
            )
            segments = list(segments_iter)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        text = " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()).strip()
        if segments:
            avg_logprob = sum(float(getattr(s, "avg_logprob", 0.0)) for s in segments) / len(segments)
            no_speech_prob = max(float(getattr(s, "no_speech_prob", 0.0)) for s in segments)
        else:
            avg_logprob = 0.0
            no_speech_prob = 1.0
        return TranscriptResult(
            text=text,
            avg_logprob=avg_logprob,
            no_speech_prob=no_speech_prob,
            latency_ms=latency_ms,
        )
