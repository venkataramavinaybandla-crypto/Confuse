# Confuse: Workflows

## Build order (backend first; each step runs on its own)
1. **Phase 1, ear daemon:** clap detection, state-aware 2/3-clap decoding, PID and lock file, local IPC, terminal launch adapters, graceful close, `listen on/off/status`.
2. **Phase 2, voice in:** AudioSource (daemon backend and direct-mic backend), VAD, Whisper, transcript hold.
3. **Phase 3, brain link:** Colab server, tunnel, bearer token, startup health check, one round-trip chat.
4. **Phase 4, tool loop:** tools, approval loop, fix loop.
5. **Phase 5, TUI:** splash, menu, sessions, plan checklist, diff panel, status header.
6. **Phase 6, packaging:** `confuse-in` on PyPI, `confuse` entry point.

## Runtime: the listening switch
1. `confuse listen on` starts the daemon detached from the terminal, writes a PID file, and sets autostart at login. On Windows the Task Scheduler task needs elevation, so a non-elevated `on` falls back to the per-user HKCU Run key and says so.
2. `confuse listen off` stops it via the PID file and removes autostart. This is the only way to stop it.
3. `confuse listen status` shows whether the daemon runs and what it is doing.
4. A second `on` while running is a no-op (lock file).
5. `confuse listen test` runs in the foreground and never launches anything: live RMS, the adapted noise floor, and every clap with its timestamp. It is the tuning tool; settings live in `config.json` in the user config dir.
6. Hidden hook for machines without a microphone: `confuse listen _inject double|triple` feeds claps straight into the daemon. It is deliberately absent from `--help`.

## Runtime: clap decoding (state-aware)
1. Daemon reads 20 ms frames and compares RMS to the calibrated noise floor.
2. **Confuse not running:** the 2nd clap within the window launches Confuse at once. Claps are then ignored for about 2 s.
3. **Confuse running:** double claps are ignored; a confirmed triple triggers close.
4. Running state comes from Confuse registering itself with the daemon over local IPC, whether the daemon or the user started it.

## Runtime: launch
1. Daemon opens a terminal through the OS adapter and runs `confuse`.
2. Confuse registers with the daemon, health-checks the Colab endpoint, and shows the menu.
3. User opens a folder, then starts or loads a session. Voice activates after this step.

## Runtime: manual launch
Typing `confuse` in any terminal works at any time. If the daemon is running it gets the registration; if not, Confuse opens the mic itself.

## Runtime: close (3 claps)
1. Cancel any running tool.
2. Drop any pending approval without applying anything.
3. Autosave the session.
4. Exit Confuse. Close the terminal window only if the daemon spawned it.

## Runtime: one voice command
1. VAD closes an utterance, Whisper transcribes it.
2. Transcript is shown and held about 1.5 s; a keypress edits or cancels it.
3. CLI sends transcript plus file tree to the model.
4. Model returns a plan and tool calls; read-only tools run automatically.
5. For any write or shell call, the CLI shows the diff or command and waits for y / n / e.
6. After changes, the CLI runs tests.
7. On failure, send the last 40 lines back and let the model retry, up to the cap, then stop and report.

## Runtime: low confidence
If Whisper confidence is below threshold, Confuse says it is confused and asks "Did you say X?" before sending anything.

## Runtime: Colab drop
Show DISCONNECTED in the header, keep the transcript, retry with the endpoint from config, never lose the pending command.

## Speed levers
- Pre-warm Whisper so cold start is not paid on every launch.
- Stream tokens from the model.
- Lazy-import heavy modules so `confuse` opens instantly.

## Git workflow
- `.gitignore` containing `agents.md` is committed first.
- Push `architecture.json`, `memory.md`, `context.md`, `workflows.md` with the code.
- Update `memory.md` whenever a decision changes.
