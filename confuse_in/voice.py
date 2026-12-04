# Role: VoiceInput controller: orchestrates AudioSource, Silero VAD, faster-whisper worker, transcript hold/confidence gate, and event emission.
# Inputs: Active session object, config dict, AudioSource, VadEndpoint, Transcriber, on_command callback, optional PromptIO for keypress/edit.
# Output: Emits speech_started/speech_ended/transcript/low_confidence/released/cancelled events and invokes on_command(text) on release or typed input.
# Threats: Voice running before a session is active, Whisper blocking UI/VAD threads, missed keypress during hold, empty transcripts, deadlock on stop().
# Stack: os, sys, time, queue, threading, dataclasses, typing, prompt_toolkit, confuse_in.{config,vad,stt}, confuse_in.audio
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from confuse_in import config as config_mod
from confuse_in.audio import AudioSource, select_audio_source
from confuse_in.stt import Transcriber, TranscriptResult
from confuse_in.vad import VadEndpoint

VOICE_EVENTS = (
    "speech_started",
    "speech_ended",
    "transcript",
    "low_confidence",
    "released",
    "cancelled",
)


@dataclass
class SessionHandle:
    """Minimal session descriptor required to activate VoiceInput."""

    session_id: str = "default"
    active: bool = True


def _session_is_active(session: Any) -> bool:
    if session is None:
        return False
    if isinstance(session, dict):
        return bool(session.get("active", False))
    return bool(getattr(session, "active", False))


def _default_on_command(text: str) -> None:
    print(f"queued command: {text}", flush=True)


class TerminalPromptIO:
    """Handles hold-window keypress checks, y/n/e confirmation, and prompt_toolkit line editing."""

    def __init__(self, interactive: bool | None = None) -> None:
        self._interactive = sys.stdin.isatty() if interactive is None else interactive

    def _read_key_nonblocking(self, timeout: float, stop_event: threading.Event) -> str | None:
        deadline = time.monotonic() + timeout
        if not self._interactive:
            while time.monotonic() < deadline and not stop_event.is_set():
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            return None

        if os.name == "nt":
            import msvcrt

            while time.monotonic() < deadline and not stop_event.is_set():
                if msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    return ch
                time.sleep(0.03)
            return None

        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while time.monotonic() < deadline and not stop_event.is_set():
                remaining = max(0.0, deadline - time.monotonic())
                ready, _, _ = select.select([sys.stdin], [], [], min(0.05, remaining))
                if ready:
                    return sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        return None

    def hold_for_action(self, text: str, hold_seconds: float, stop_event: threading.Event) -> str:
        """Show transcript for hold_seconds; return 'release', 'cancel', or 'edit'."""
        print(f"[voice] {text}  (holding {hold_seconds:.1f}s: [e]dit / [c]ancel)", flush=True)
        key = self._read_key_nonblocking(hold_seconds, stop_event)
        if stop_event.is_set():
            return "cancel"
        if key is None:
            return "release"
        low = key.lower()
        if low in ("c", "n", "\x1b"):
            return "cancel"
        if low in ("e", "\r", "\n"):
            return "edit"
        return "release"

    def wait_confirm(self, text: str, stop_event: threading.Event) -> str:
        """Ask y/n/e on low confidence; return 'y', 'n', or 'e'."""
        print(f"I'm confused. Did you say: {text}? [y/n/e]", flush=True)
        if not self._interactive:
            return "n"
        while not stop_event.is_set():
            key = self._read_key_nonblocking(0.25, stop_event)
            if key is None:
                continue
            low = key.lower()
            if low in ("y", "n", "e"):
                return low
        return "n"

    def edit_text(self, text: str) -> str:
        """Let the user edit the transcript using prompt_toolkit (or plain input)."""
        if not self._interactive:
            return text
        try:
            from prompt_toolkit import prompt

            return prompt("Edit > ", default=text).strip()
        except Exception:
            try:
                return input(f"Edit [{text}] > ").strip() or text
            except EOFError:
                return ""


class VoiceInput:
    """Session-gated voice input controller driving AudioSource -> VAD -> Whisper -> Gate."""

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        audio_source: AudioSource | None = None,
        vad: VadEndpoint | None = None,
        transcriber: Transcriber | None = None,
        on_command: Callable[[str], None] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        prompt_io: Any = None,
    ) -> None:
        self.cfg = cfg if cfg is not None else config_mod.load()
        self._injected_source = audio_source
        self._source: AudioSource | None = None
        self.vad = vad if vad is not None else VadEndpoint(self.cfg)
        self.transcriber = transcriber if transcriber is not None else Transcriber(self.cfg)
        self.on_command: Callable[[str], None] = on_command or _default_on_command
        self._on_event = on_event
        self._prompt_io = prompt_io if prompt_io is not None else TerminalPromptIO()

        voice_cfg = self.cfg.get("voice", {})
        self.hold_seconds = float(voice_cfg.get("hold_seconds", 1.5))
        self.avg_logprob_threshold = float(voice_cfg.get("avg_logprob_threshold", -0.8))
        self.no_speech_prob_threshold = float(voice_cfg.get("no_speech_prob_threshold", 0.6))

        self._listeners: dict[str, list[Callable[[dict[str, Any]], None]]] = {ev: [] for ev in VOICE_EVENTS}
        self._stt_queue: queue.Queue[Any] = queue.Queue(maxsize=16)
        self._stop = threading.Event()
        self._active = False
        self._audio_thread: threading.Thread | None = None
        self._stt_thread: threading.Thread | None = None

    @property
    def is_active(self) -> bool:
        return self._active and not self._stop.is_set()

    def on(self, event_name: str, callback: Callable[[dict[str, Any]], None]) -> None:
        if event_name not in self._listeners:
            raise ValueError(f"Unknown voice event: {event_name!r}")
        self._listeners[event_name].append(callback)

    def _emit(self, event_name: str, payload: dict[str, Any] | None = None) -> None:
        data = payload or {}
        if self._on_event is not None:
            self._on_event(event_name, data)
        for cb in list(self._listeners.get(event_name, ())):
            cb(data)

    def is_low_confidence(self, result: TranscriptResult) -> bool:
        return (
            result.avg_logprob < self.avg_logprob_threshold
            or result.no_speech_prob > self.no_speech_prob_threshold
        )

    def submit_text(self, text: str) -> None:
        """Feed a typed command through the same command handler path as voice."""
        cleaned = text.strip()
        if not cleaned:
            return
        self._emit("released", {"text": cleaned, "source": "typed"})
        self.on_command(cleaned)

    def start(self, session: Any, on_status: Callable[[str], None] | None = None) -> None:
        if not _session_is_active(session):
            raise ValueError("VoiceInput cannot start without an active session")
        if self._active:
            return
        self._stop.clear()
        self.vad.reset()
        self.transcriber.prewarm_async(on_status=on_status)

        source = self._injected_source if self._injected_source is not None else select_audio_source(self.cfg)
        source.start()
        self._source = source
        self._active = True

        self._audio_thread = threading.Thread(target=self._audio_loop, daemon=True, name="voice-vad")
        self._stt_thread = threading.Thread(target=self._stt_loop, daemon=True, name="voice-stt")
        self._audio_thread.start()
        self._stt_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._active = False
        if self._source is not None:
            try:
                self._source.stop()
            except Exception:
                pass
            self._source = None
        try:
            self._stt_queue.put_nowait(None)
        except queue.Full:
            pass
        if self._audio_thread is not None:
            self._audio_thread.join(timeout=2.0)
            self._audio_thread = None
        if self._stt_thread is not None:
            self._stt_thread.join(timeout=2.0)
            self._stt_thread = None
        while not self._stt_queue.empty():
            try:
                self._stt_queue.get_nowait()
            except queue.Empty:
                break
        self.vad.reset()

    def _audio_loop(self) -> None:
        source = self._source
        while not self._stop.is_set() and source is not None and source.is_running:
            pcm = source.read(timeout=0.1)
            if pcm is None:
                continue
            for ev in self.vad.feed(pcm):
                self._handle_vad_event(ev)
        final_ev = self.vad.flush()
        if final_ev is not None and not self._stop.is_set():
            self._handle_vad_event(final_ev)

    def _handle_vad_event(self, ev: Any) -> None:
        if ev.kind == "speech_started":
            self._emit("speech_started", {})
        elif ev.kind == "speech_ended":
            self._emit("speech_ended", {"speech_ms": ev.speech_ms, "discarded": ev.discarded})
            if not ev.discarded and ev.audio is not None and ev.audio.size > 0:
                try:
                    self._stt_queue.put_nowait(ev.audio)
                except queue.Full:
                    try:
                        self._stt_queue.get_nowait()
                        self._stt_queue.put_nowait(ev.audio)
                    except queue.Empty:
                        pass

    def _stt_loop(self) -> None:
        while not self._stop.is_set():
            try:
                audio = self._stt_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if audio is None or self._stop.is_set():
                break
            result = self.transcriber.transcribe(audio)
            if self._stop.is_set():
                break
            self._handle_transcript(result)

    def _handle_transcript(self, result: TranscriptResult) -> None:
        text = result.text.strip()
        if not text:
            self._emit("cancelled", {"text": "", "reason": "empty"})
            return

        payload = {
            "text": text,
            "avg_logprob": result.avg_logprob,
            "no_speech_prob": result.no_speech_prob,
            "latency_ms": result.latency_ms,
        }

        if self.is_low_confidence(result):
            self._emit("low_confidence", payload)
            choice = self._prompt_io.wait_confirm(text, self._stop)
            if self._stop.is_set() or choice == "n":
                self._emit("cancelled", {"text": text, "reason": "rejected"})
                return
            if choice == "e":
                edited = self._prompt_io.edit_text(text)
                if not edited:
                    self._emit("cancelled", {"text": text, "reason": "empty_edit"})
                    return
                self._emit("released", {"text": edited, "source": "edited", "latency_ms": result.latency_ms})
                self.on_command(edited)
                return
            self._emit("released", {"text": text, "source": "voice", "latency_ms": result.latency_ms})
            self.on_command(text)
            return

        self._emit("transcript", payload)
        action = self._prompt_io.hold_for_action(text, self.hold_seconds, self._stop)
        if action == "cancel" or self._stop.is_set():
            self._emit("cancelled", {"text": text, "reason": "user_cancelled"})
            return
        if action == "edit":
            edited = self._prompt_io.edit_text(text)
            if not edited:
                self._emit("cancelled", {"text": text, "reason": "empty_edit"})
                return
            self._emit("released", {"text": edited, "source": "edited", "latency_ms": result.latency_ms})
            self.on_command(edited)
            return
        self._emit("released", {"text": text, "source": "voice", "latency_ms": result.latency_ms})
        self.on_command(text)
