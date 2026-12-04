# Confuse: Project Memory

Long-term decisions and rules. Append, never silently rewrite. Newest at the bottom.

## Identity
- **Name:** Confuse
- **One line:** A voice-controlled CLI coding agent. Clap twice to open it, clap three times to close it.
- **Interface:** Terminal TUI (rubber-duck splash, yellow on near-black), voice and typing work together, no modes.
- **Package:** `pip install confuse-in`, then run `confuse`.
- **Model:** Freebuff Deepseek-v4.1-flash-low, hosted on a Colab cell, swappable from Manage Models.
- **Priority:** speed. Credits are not a concern; every phase must run as fast as possible without a quality drop.

## Decisions
| Date | Decision | Why |
|------|----------|-----|
| 2026-12-04 | Hybrid architecture: speech and tools run locally, the coding LLM runs on a Colab GPU | Free GPU, file access stays on the local machine |
| 2026-12-04 | Dual architecture: an always-on ear daemon plus the Confuse app, as separate processes | The daemon must work with every terminal closed |
| 2026-12-04 | Listening switch is a pair of commands (default: `confuse listen on` / `confuse listen off`); it is the only way to stop the daemon | Single explicit off path |
| 2026-12-04 | 2 claps = open a terminal and run `confuse`; 3 claps = close Confuse | Hands-free open and close |
| 2026-12-04 | Clap decoding is state-aware: not running, fire on the 2nd clap instantly; running, act only on a confirmed triple | A triple starts with a double; this removes launch lag |
| 2026-12-04 | After a launch, ignore claps for about 2 s | A stray third clap must not close the app it just opened |
| 2026-12-04 | The daemon owns the mic and shares audio over local IPC; with no daemon, Confuse opens the mic itself (AudioSource interface, two backends) | Two processes fighting over one mic is a known failure |
| 2026-12-04 | Closing = graceful exit (cancel tool, drop pending approval, autosave, exit); the terminal window closes only if the daemon spawned it | Never kill a window holding the user's other work |
| 2026-12-04 | `confuse` can always be typed manually, with or without the daemon | Nothing restrains manual use |
| 2026-12-04 | Voice stays inactive until a folder is opened and a session is started or loaded | User-defined precondition |
| 2026-12-04 | Colab cell must already be running; Confuse health-checks the endpoint at startup and shows status in the header | Fail early, not mid-command |
| 2026-12-04 | Tunnel baseline = cloudflared quick tunnel plus bearer token | Free, no port forwarding, token stops strangers using the GPU |
| 2026-12-04 | Patches use search/replace blocks, not unified diffs | Small models mangle diff line numbers |
| 2026-12-04 | Write and shell actions need keypress approval; voice "yes" never approves destructive actions | A mishear must never run `rm` |
| 2026-12-04 | Plain Python loop, no heavy agent frameworks | Simplest path, fewest failure modes |
| 2026-12-04 | Build backend first, starting with Phase 1 (the clap daemon) | User-defined order |

## Privacy rules for the always-on mic
- Clap detector keeps only a few seconds of audio in a RAM ring buffer.
- Audio is never written to disk and never sent anywhere while only listening for claps.
- `confuse listen status` reports exactly what the daemon is doing.

## Open decisions
- Tunnel URL changes each Colab run on quick tunnels; a stable-domain option is to be chosen in Phase 3.
- PyPI availability of `confuse-in` is unverified and must be checked before publishing.
- Whether "Explain" is a first-class mode or branding only is unanswered.
- Terminal launch and autostart need OS-specific adapters; the target OS has not been given, so adapters for Windows, macOS and Linux are planned.

## Git rules
- `agents.md` is **never** pushed (listed in `.gitignore`).
- `architecture.json`, `memory.md`, `context.md`, `workflows.md` **are** pushed.

## Kickoff checklist
- [ ] `agents.md` created and gitignored
- [ ] `persona_maaaaa.txt` in place
- [ ] Repo created, `.gitignore` committed before the first push

## Phase 1 build log

### 2026-12-04 — Ear daemon, clap decoding, plumbing (done)
Built: `confuse-in` package (`confuse_in` import name), console script `confuse`; detached ear daemon with PID + OS lock (Windows: named pipe IPC, DETACHED_PROCESS/NO_WINDOW; POSIX: new session, Unix socket), `listen on|off|status|test`; autostart per OS (Task Scheduler / launchd LaunchAgent / systemd user unit with XDG fallback); pure RMS detector (20 ms frames, 2 s calibration, slow floor adaptation, rise + fast-decay shape check, 120 ms refractory); state-aware decoder (2 claps launch instantly, 3 within 1 s close while running, ~2 s post-launch ignore); local IPC (`register`, `unregister`, `heartbeat`, `close`, `status`, plus `inject`/`shutdown` for control), authkey in a user-only state file, heartbeat + psutil watchdog that falls back to launch mode when Confuse dies; terminal adapters (wt/cmd, Terminal.app via AppleScript, eight Linux emulators); minimal app in `confuse_in/app.py`; 24 pytest tests over synthetic frames.

Deviations (docs updated):
- Windows autostart: `schtasks /sc onlogon` returns "Access is denied" without elevation on the host. `on` still tries Task Scheduler first, then falls back to the per-user `HKCU\...\Run` value and reports which one it used. `off` removes both. Recorded in `architecture.json` and `workflows.md`.
- Windows terminal launch: `wt.exe` on the host is a 0-byte App Execution Alias stub, so it is treated as absent and `cmd.exe /c` is used. The command line is built as a single raw string because cmd needs one extra layer of quotes around a quoted interpreter path; passing an argv list made Python escape the inner quotes and the launch silently failed.
- Detector defaults tuned against this host's real microphone: `min_rms` 0.08 and `peak_ratio` 5.0 (at 0.02/4.0 ambient bursts produced false claps). Both are config values in the user config dir, not architecture constants.
- Side effect avoided by design: the daemon keeps only RMS frame values in a `deque` (a few seconds), never raw audio. Nothing is written to disk and no network code exists in Phase 1.

Dependencies: only the allowed set — `sounddevice`, `numpy`, `psutil`, `platformdirs`, with `pytest` as a dev extra. No other dependency was added, so no extra justification entry is needed.

Limitations:
- macOS and Linux adapters are implemented but were not executed on this Windows host; only the Windows path is verified end to end.
- Terminal.app keeps its window open unless the window title contains `confuse-ear`; the app asks AppleScript to close that window after a daemon-spawned session, which is best effort.
- If a terminal emulator is configured to "hold" on exit, the spawned window stays open. Wings, tilix and similar are not in the detection list.
- `psutil.pid_exists` can be true for a recycled PID; the watchdog may grant one extra grace period in that rare case.
- `confuse listen test` is the only way to see live RMS; thresholds are not auto-tuned.

## Phase 2 build log

### 2026-12-04 — Voice input: AudioSource, Silero VAD, faster-whisper, hold/confidence gate (done)
Built:
- `confuse_in/audio/` (`AudioSource` ABC, `DaemonAudioSource`, `DirectMicAudioSource`, `select_audio_source()`): yields 16 kHz mono 16-bit PCM frames with linear resampling when device rate differs; auto-selects `DaemonAudioSource` when the ear daemon is running and Confuse is registered, otherwise `DirectMicAudioSource`.
- `confuse_in/ear/daemon.py` & `confuse_in/ear/audio.py`: added `subscribe_audio` / `unsubscribe_audio` IPC messages; daemon forwards PCM16 frames over local IPC only while a registered Confuse client is subscribed and stops immediately on unsubscribe, disconnect, or client death, while clap detection continues independently.
- `confuse_in/vad.py` (`VadEndpoint`): Silero VAD (ONNX) over 512-sample (32 ms) chunks with configurable pre-roll (~300 ms), minimum blip rejection (250 ms), silence endpointing (400 ms), and hard max utterance cap (15000 ms) stored in `config.py`.
- `confuse_in/stt.py` (`Transcriber`): `faster-whisper` (`small.en`, auto CUDA/float16 or CPU/int8, `beam_size=1`, `condition_on_previous_text=False`, English for `.en`, `word_timestamps=False`, `vad_filter=False`), background pre-warm with dummy inference and first-run download status line, plus per-utterance `latency_ms` reporting.
- `confuse_in/voice.py` (`VoiceInput`, `SessionHandle`, `TerminalPromptIO`): session-gated controller (`start(session)` refuses inactive/None sessions) emitting `speech_started`, `speech_ended`, `transcript`, `low_confidence`, `released`, `cancelled`; 1.5 s hold with keypress edit/cancel, low-confidence `y/n/e` confirmation (`I'm confused. Did you say: <text>?`), and unified `on_command(text)` path for both voice and typed input.
- `confuse_in/cli.py` & `confuse_in/app.py`: added `confuse voice test` diagnostic command and minimal `create_app_voice` hook (inactive until session starts).
- `tests/`: added `test_audio_sources.py`, `test_vad.py`, `test_voice_pipeline.py`; full suite 39/39 passing (including real `small.en` smoke test).

Deviations:
- None from `architecture.json` or `workflows.md`. Implementation note: set `HF_HUB_DISABLE_XET=1` by default in `confuse_in/stt.py` before importing `faster_whisper` because `hf_xet` stalled at 63.9 MB on this Windows host while standard HTTP download completed cleanly.

Dependencies:
- Added `faster-whisper>=1.0`, `silero-vad>=5.1`, `onnxruntime>=1.17`, `prompt_toolkit>=3.0`, `rich>=13.0` to `pyproject.toml` (all within the Phase 2 allowed set).

Measured latency (this host, CPU `int8`, `small.en`):
- Pre-warm (cached load + 0.5 s dummy inference): 6039 ms.
- 1.0 s audio transcription (`beam_size=1`, `vad_filter=False`): 3184.5 ms.

Limitations:
- On CPU-only hosts, `small.en` (`int8`) inference is ~3.2 s for 1 s of audio; CUDA (`float16`) or a smaller model (e.g. `base.en` via config) is needed for sub-second CPU latency.
- `TerminalPromptIO` interactive keypress hold/edit requires a TTY; non-TTY runs (such as piped subprocess tests) auto-release after `hold_seconds`.
